#!/usr/bin/env python3
"""parcellary_engine.py - Spatial, lookup, sorting, sync & lot-parcel migration engine for ParcellaryDB."""
import csv
import json
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import Point, Polygon, MultiPolygon
from shapely.ops import unary_union
from shapely.validation import make_valid

LOCATION_FIELDS = {'BARANGAY', 'BRGY', 'MUNICIPALITY', 'CITYMUN', 'PROVINCE', 'PROV', 'ISLAND'}
NUMERIC_FIELDS = {'TOTROUND', 'AFFROUND', 'REMROUND', 'LOTAREA', 'AFFECTEDAREA', 'REMAININGAREA', 'ID_NUM'}
ALPHANUM_FIELDS = {'LOTNUMBER', 'LOTNO', 'SURVEYPLAN', 'SURVEYNO', 'BLOCKNUMBER', 'BLOCKNO'}


def norm_header(s: str) -> str:
    return re.sub(r'[ _\-.]+', '', (s or '').lstrip('\ufeff').strip()).upper()



def read_text_resilient(file_path: str) -> str:
    """Read text across UTF-8 BOM, UTF-8, Windows-1252 (0xD1 / N-tilde), and Latin-1 safely."""
    raw = open(file_path, 'rb').read()
    for enc in ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('latin-1', errors='replace')

def strip_lot_prefix(s: str) -> str:
    up = (s or '').strip().upper()
    # Strip trailing parenthetical survey plan tag e.g. "2877 (CAD 456-D)"
    up = re.sub(r'\s*\([^)]*\)\s*$', '', up).strip()
    # Strip common surveying prefixes: LOT, LOT NO., LOT #, LOT-, LOT_, L-, L.
    up = re.sub(r'^(?:LOT\s*(?:NO\.?|#)?[\s\-_.:]*|L[\-._]\s*)', '', up).strip()
    return up


def round_half_up(val: float) -> int:
    return -int(math.floor(-val + 0.5)) if val < 0 else int(math.floor(val + 0.5))


def alphanum_key(val: str) -> Tuple[int, str, str]:
    s = strip_lot_prefix(val)
    m = re.match(r'^[\s\-]*(\d+)(.*)$', s)
    if m:
        return (int(m.group(1)), re.sub(r'\-+', ' ', m.group(2)).strip(), s)
    return (999_999_999, s, s)


def sort_records(rows: List[Dict[str, Any]], sort_specs: Optional[List[Tuple[str, str]]] = None) -> List[Dict[str, Any]]:
    """Multi-level sort where missing/blank location fields are ALWAYS pushed to the end."""
    specs = sort_specs or [
        ('Province', 'Asc'),
        ('Municipality', 'Asc'),
        ('Barangay', 'Asc'),
        ('LotNumber', 'Asc'),
    ]
    result = list(rows)
    for field, direction in reversed(specs):
        desc = direction.strip().lower().startswith('desc')
        f_up = norm_header(field)
        if f_up in LOCATION_FIELDS:
            present = [r for r in result if str(r.get(field, '') or '').strip() != '']
            missing = [r for r in result if str(r.get(field, '') or '').strip() == '']
            present.sort(key=lambda r: str(r.get(field, '') or '').strip().upper(), reverse=desc)
            result = present + missing
        elif f_up in NUMERIC_FIELDS:
            def num_key(rec: Dict[str, Any], f=field, d=desc) -> float:
                try:
                    v = float(str(rec.get(f, '') or '').replace(',', '').strip())
                except Exception:
                    v = float('inf')
                return -v if d else v
            result.sort(key=num_key)
        elif f_up in ALPHANUM_FIELDS:
            result.sort(key=lambda r, f=field: alphanum_key(str(r.get(f, '') or '')), reverse=desc)
        else:
            result.sort(key=lambda r, f=field: str(r.get(f, '') or '').strip().upper(), reverse=desc)
    return result


def nearest_road_angle_rad(pt_xy: Tuple[float, float], road_lines: List[List[Tuple[float, float]]]) -> float:
    px, py = pt_xy
    best_d2 = float('inf')
    best_ang = 0.0
    for pts in road_lines:
        if len(pts) < 2:
            continue
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            dx, dy = x2 - x1, y2 - y1
            seg_len2 = dx * dx + dy * dy
            if seg_len2 <= 1e-12:
                continue
            t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_len2))
            cx, cy = x1 + t * dx, y1 + t * dy
            d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 < best_d2:
                best_d2 = d2
                ang = math.atan2(dy, dx)
                while ang > math.pi * 0.5:
                    ang -= math.pi
                while ang <= -math.pi * 0.5:
                    ang += math.pi
                best_ang = ang
    return round(best_ang, 6)


def parse_coord_ring(
    coord_str: str,
    tp_e: Optional[float] = None,
    tp_n: Optional[float] = None,
    tp_tol: float = 0.05,
) -> List[Tuple[float, float]]:
    tokens = [t for t in re.split(r'[,;()\s]+', (coord_str or '').strip()) if t]
    pts: List[Tuple[float, float]] = []
    for i in range(0, len(tokens) - 1, 2):
        try:
            pts.append((float(tokens[i]), float(tokens[i + 1])))
        except ValueError:
            continue
    if pts and tp_e is not None and tp_n is not None:
        if math.hypot(pts[0][0] - tp_e, pts[0][1] - tp_n) < tp_tol:
            pts = pts[1:]
    cleaned: List[Tuple[float, float]] = []
    for p in pts:
        if not cleaned or math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > 1e-4:
            cleaned.append(p)
    if len(cleaned) >= 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-4:
        cleaned.pop()
    return cleaned


class LotDatabaseIndex:
    """Fast indexed lookup by (LotNumber + SurveyPlan + BlockNumber), LotParcelHandle, ID, or LotNumber."""
    def __init__(self, records: List[Dict[str, Any]]):
        self.records = records
        self.by_lot_survey: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
        self.by_handle: Dict[str, Dict[str, Any]] = {}
        self.by_id: Dict[str, Dict[str, Any]] = {}
        self.by_lot: Dict[str, List[Dict[str, Any]]] = {}

        for r in records:
            lot_k = strip_lot_prefix(r.get('LotNumber', ''))
            srv_k = (r.get('SurveyPlan', '') or '').strip().upper()
            blk_k = (r.get('BlockNumber', '') or '').strip().upper()
            hdl_k = (r.get('LotParcelHandle', '') or '').strip().upper()
            id_k = (r.get('ID', '') or '').strip().upper()

            self.by_lot_survey.setdefault((lot_k, srv_k, blk_k), []).append(r)
            self.by_lot.setdefault(lot_k, []).append(r)
            if hdl_k:
                self.by_handle[hdl_k] = r
            if id_k:
                self.by_id[id_k] = r

    def lookup(
        self,
        lot_no: str,
        survey_plan: str = '',
        block_no: str = '',
        handle: str = '',
        lot_id: str = '',
        ref_xy: Optional[Tuple[float, float]] = None,
    ) -> Optional[Dict[str, Any]]:
        lot_k = strip_lot_prefix(lot_no)
        srv_k = (survey_plan or '').strip().upper()
        blk_k = (block_no or '').strip().upper()
        hdl_k = (handle or '').strip().upper()
        id_k = (lot_id or '').strip().upper()

        exact = self.by_lot_survey.get((lot_k, srv_k, blk_k), [])
        if len(exact) == 1:
            return exact[0]
        if srv_k:
            by_ls = [r for r in self.by_lot.get(lot_k, []) if (r.get('SurveyPlan', '') or '').strip().upper() == srv_k]
            if len(by_ls) == 1:
                return by_ls[0]
        if hdl_k and hdl_k in self.by_handle:
            return self.by_handle[hdl_k]
        if id_k and id_k in self.by_id:
            return self.by_id[id_k]

        pool = exact or self.by_lot.get(lot_k, [])
        if not pool:
            return None
        if len(pool) == 1 or ref_xy is None:
            return pool[0]
        return min(pool, key=lambda r: math.hypot(r['Centroid'][0] - ref_xy[0], r['Centroid'][1] - ref_xy[1]))


def _read_text_with_fallback(path: str) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()

def load_lot_parcel_db(db_path: str) -> List[Dict[str, Any]]:
    with open(db_path, 'r', encoding='cp1252', errors='replace') as f:
        lines = [ln.rstrip('\r\n') for ln in f if ln.strip()]
    if not lines:
        return []
    delim = '|' if '|' in lines[0] else '\t'
    headers = [h.strip() for h in lines[0].split(delim)]
    hmap = {norm_header(h): idx for idx, h in enumerate(headers)}

    def col(parts: List[str], *aliases: str) -> str:
        for a in aliases:
            idx = hmap.get(norm_header(a))
            if idx is not None and idx < len(parts):
                return parts[idx].strip()
        return ''

    seen = set()
    records: List[Dict[str, Any]] = []
    for raw in lines[1:]:
        parts = raw.split(delim)
        lot_no = col(parts, 'LotNumber', 'LotNo', 'Lot')
        blk_no = col(parts, 'BlockNumber', 'BlockNo', 'BlkNo')
        srv_no = col(parts, 'SurveyPlan', 'SurveyNo', 'Survey')
        corr_id = col(parts, 'CorridorId', 'Corridor')
        dedup_key = (strip_lot_prefix(lot_no), blk_no.upper(), srv_no.upper(), corr_id.upper())
        if dedup_key in seen:
            continue

        tp_e_s = col(parts, 'TiePointEasting', 'TpEasting')
        tp_n_s = col(parts, 'TiePointNorthing', 'TpNorthing')
        tp_e = float(tp_e_s) if tp_e_s else None
        tp_n = float(tp_n_s) if tp_n_s else None

        ring = parse_coord_ring(col(parts, 'Coordinates', 'Coords', 'LotAreaCoordinates'), tp_e, tp_n)
        if len(ring) < 3:
            continue
        poly = make_valid(Polygon(ring))
        if poly.is_empty or poly.area <= 1e-4:
            continue

        seen.add(dedup_key)
        c = poly.centroid
        def _f(val: str, default: float = 0.0) -> float:
            try:
                return float(val) if val else default
            except Exception:
                return default

        def _i(val: str, default: int = 0) -> int:
            try:
                return int(round(float(val))) if val else default
            except Exception:
                return default

        def _j(val: str):
            if not val:
                return []
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, list) else []
            except Exception:
                return []

        lot_area_s = col(parts, 'LotArea')
        aff_area_s = col(parts, 'AffectedArea')
        rem_area_s = col(parts, 'RemainingArea')
        tot_rnd_s = col(parts, 'TotRound')
        aff_rnd_s = col(parts, 'AffRound')
        rem_rnd_s = col(parts, 'RemRound')
        hi_s = col(parts, 'Highlight').upper()

        rec_obj: Dict[str, Any] = {
            'ID': col(parts, 'ID', 'LotID', 'ParcelID'),
            'LotParcelHandle': col(parts, 'LotParcelHandle', 'ParcelHandle', 'Handle'),
            'DateCreated': col(parts, 'DateCreated'),
            'LotNumber': lot_no,
            'BlockNumber': blk_no,
            'SurveyPlan': srv_no,
            'TiePointDesc': col(parts, 'TiePointDesc', 'TiePointDescription'),
            'TiePointEasting': tp_e_s,
            'TiePointNorthing': tp_n_s,
            'CornerDescription': col(parts, 'CornerDescription'),
            'Type': col(parts, 'Type'),
            'GeodeticEngineer': col(parts, 'GeodeticEngineer'),
            'DateSurveyed': col(parts, 'DateSurveyed'),
            'Claimant': col(parts, 'Claimant'),
            'Owner': col(parts, 'Owner'),
            'Barangay': col(parts, 'Barangay', 'Brgy'),
            'Municipality': col(parts, 'Municipality', 'CityMun', 'City'),
            'Province': col(parts, 'Province', 'Prov'),
            'Island': col(parts, 'Island'),
            'TctNo': col(parts, 'TctNo', 'TCT'),
            'TaxDecNo': col(parts, 'TaxDecNo', 'TaxDec'),
            'Ring': ring,
            'PolyArea': round(poly.area, 4),
            'Centroid': (round(c.x, 4), round(c.y, 4)),
        }
        if lot_area_s or aff_area_s or tot_rnd_s or col(parts, 'AffLoopsJson'):
            tot_aff_s = col(parts, 'TotalAffectedArea')
            rec_obj.update({
                'CorridorId': corr_id or 'Main',
                'LotArea': _f(lot_area_s, round(poly.area, 3)),
                'AffectedArea': _f(aff_area_s, 0.0),
                'TotalAffectedArea': _f(tot_aff_s, _f(aff_area_s, 0.0)),
                'RemainingArea': _f(rem_area_s, 0.0),
                'TotRound': _i(tot_rnd_s, round_half_up(poly.area)),
                'AffRound': _i(aff_rnd_s, 0),
                'RemRound': _i(rem_rnd_s, 0),
                'StartSta': col(parts, 'StartSta'),
                'EndSta': col(parts, 'EndSta'),
                'RowSide': col(parts, 'RowSide'),
                'Remarks': col(parts, 'Remarks'),
                'SyncStatus': col(parts, 'SyncStatus') or 'LOADED',
                'Highlight': hi_s in ('TRUE', '1', 'YES'),
                'AffLoops': _j(col(parts, 'AffLoopsJson')),
                'IslandLabels': _j(col(parts, 'IslandLabelsJson')),
            })
        records.append(rec_obj)
    return records



def _merge_qc_remarks(*parts: str) -> str:
    """Keep only unique QC issue tags in Remarks (never SyncStatus tokens)."""
    sync_tokens = {
        'SYNCED', 'SYNCED_FROM_LOTDB', 'LOT_REPOSITIONED', 'ROAD_SHIFTED',
        'NEWLY_AFFECTED', 'NO_LONGER_AFFECTED', 'NOT_IN_LOTDB_RETAINED', 'LOADED'
    }
    seen = set()
    out: List[str] = []
    for p in parts:
        for tok in (p or '').split(';'):
            t = tok.strip()
            if not t or t.upper() in sync_tokens:
                continue
            key = t.upper()
            if key not in seen:
                seen.add(key)
                out.append(t)
    return '; '.join(out)


def _extract_aff_loops_and_labels(
    inter: Any,
    corridor_rings: List[List[Tuple[float, float]]],
    min_piece_area: float,
) -> Tuple[List[List[List[float]]], List[Dict[str, Any]], int]:
    polys: List[Polygon] = []
    if isinstance(inter, Polygon):
        if inter.area >= min_piece_area:
            polys = [inter]
    elif isinstance(inter, MultiPolygon):
        polys = [g for g in inter.geoms if g.area >= min_piece_area]
    else:
        polys = [g for g in getattr(inter, 'geoms', []) if isinstance(g, Polygon) and g.area >= min_piece_area]

    loops: List[List[List[float]]] = []
    labels: List[Dict[str, Any]] = []
    for p in polys:
        loops.append([[round(x, 4), round(y, 4)] for x, y in list(p.exterior.coords)[:-1]])
        pc = p.centroid
        p_rnd = round_half_up(p.area)
        labels.append({
            'X': round(pc.x, 4),
            'Y': round(pc.y, 4),
            'AreaRound': p_rnd,
            'Text': f'A={p_rnd:,} Sq.M.',
            'AngleRad': nearest_road_angle_rad((pc.x, pc.y), corridor_rings),
        })
    return loops, labels, len(polys)



def _safe_valid_polygon(pts: List[Tuple[float, float]]):
    """Build a valid Polygon from coordinate points using make_valid and buffer(0) fallback."""
    if not pts or len(pts) < 3:
        return None
    clean_pts = []
    for p in pts:
        try:
            x, y = float(p[0]), float(p[1])
        except Exception:
            continue
        if math.isfinite(x) and math.isfinite(y):
            if not clean_pts or math.hypot(x - clean_pts[-1][0], y - clean_pts[-1][1]) > 1e-6:
                clean_pts.append((x, y))
    if len(clean_pts) < 3:
        return None
    try:
        poly = Polygon(clean_pts)
        if not poly.is_valid:
            poly = make_valid(poly)
        if poly is None or poly.is_empty:
            poly = Polygon(clean_pts).buffer(0)
        return poly if (poly is not None and not poly.is_empty and poly.area > 1e-5) else None
    except Exception:
        try:
            poly = Polygon(clean_pts).buffer(0)
            return poly if (poly is not None and not poly.is_empty and poly.area > 1e-5) else None
        except Exception:
            return None

def build_corridor_union(corridor_rings: List[Any]) -> Tuple[Optional[Any], List[List[Tuple[float, float]]]]:
    """Build a valid corridor Polygon/MultiPolygon from closed rings OR open parallel ROW polylines.
    Returns (corridor_union_geom, line_chains_for_angle).
    """
    from shapely.geometry import LineString
    from shapely.ops import linemerge, polygonize

    closed_polys: List[Any] = []
    open_chains: List[List[Tuple[float, float]]] = []
    angle_lines: List[List[Tuple[float, float]]] = []

    for item in corridor_rings or []:
        is_closed = None
        raw_pts = item
        if isinstance(item, dict):
            raw_pts = item.get('points') or item.get('Points') or []
            is_closed = item.get('closed') if 'closed' in item else item.get('Closed')
        pts: List[Tuple[float, float]] = []
        for p in raw_pts or []:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                xy = (float(p[0]), float(p[1]))
                if not pts or math.hypot(xy[0] - pts[-1][0], xy[1] - pts[-1][1]) > 1e-6:
                    pts.append(xy)
        if len(pts) < 2:
            continue
        angle_lines.append(pts)

        # Auto-detect closed if flag wasn't passed
        if is_closed is None:
            is_closed = len(pts) >= 3 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.5

        if is_closed and len(pts) >= 3:
            poly = make_valid(Polygon(pts))
            if not poly.is_empty and poly.area > 1e-4:
                closed_polys.append(poly)
        else:
            open_chains.append(pts)

    # Merge touching open segments into continuous chains
    if len(open_chains) > 2:
        merged = linemerge([LineString(c) for c in open_chains if len(c) >= 2])
        merged_list: List[List[Tuple[float, float]]] = []
        if merged.geom_type == 'LineString':
            merged_list = [list(merged.coords)]
        elif merged.geom_type == 'MultiLineString':
            merged_list = [list(g.coords) for g in merged.geoms]
        if merged_list:
            open_chains = merged_list

    # Check if open chains form closed polygons naturally (e.g., 4 lines forming a box)
    if len(open_chains) >= 3:
        poly_from_lines = list(polygonize([LineString(c) for c in open_chains if len(c) >= 2]))
        for p in poly_from_lines:
            vp = make_valid(p)
            if not vp.is_empty and vp.area > 1e-4:
                closed_polys.append(vp)

    # Stitch 2 open parallel ROW polylines (Left edge + Right edge) into a single closed corridor
    if len(open_chains) == 2:
        c1, c2 = open_chains[0], open_chains[1]
        # Compare end-cap distances to avoid twisted bowtie
        d_rev = math.hypot(c1[-1][0] - c2[-1][0], c1[-1][1] - c2[-1][1]) + math.hypot(c2[0][0] - c1[0][0], c2[0][1] - c1[0][1])
        d_fwd = math.hypot(c1[-1][0] - c2[0][0], c1[-1][1] - c2[0][1]) + math.hypot(c2[-1][0] - c1[0][0], c2[-1][1] - c1[0][1])
        stitched = (c1 + list(reversed(c2))) if d_rev <= d_fwd else (c1 + c2)
        if len(stitched) >= 3:
            sp = make_valid(Polygon(stitched))
            if not sp.is_empty and sp.area > 1e-4:
                closed_polys.append(sp)
    elif len(open_chains) == 1 and not closed_polys and len(open_chains[0]) >= 3:
        # Fallback: single unclosed polyline treated as closed loop if endpoints are reasonably close or user selected 1 curve
        sp = make_valid(Polygon(open_chains[0]))
        if not sp.is_empty and sp.area > 1e-4:
            closed_polys.append(sp)

    if not closed_polys:
        return None, angle_lines
    return unary_union(closed_polys), angle_lines


def _fmt_station_meters(val: float) -> str:
    km = int(val // 1000)
    rem = val - (km * 1000)
    return f"{km}+{rem:06.2f}"


def _build_alignment_line(alignment: Optional[Dict[str, Any]], corridor_id: str = ''):
    if not isinstance(alignment, dict):
        return None, 0.0
    target_aln = alignment
    alns = alignment.get('alignments')
    if corridor_id and isinstance(alns, list):
        cid_up = corridor_id.strip().upper()
        for cand in alns:
            if isinstance(cand, dict) and str(cand.get('alignment_id', '') or '').strip().upper() == cid_up:
                target_aln = cand
                break
    raw_pts = target_aln.get('points')
    alignment = target_aln
    if not isinstance(raw_pts, (list, tuple)) or len(raw_pts) < 2:
        return None, 0.0
    clean_pts = []
    for p in raw_pts:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            try:
                x_val = float(p[0])
                y_val = float(p[1])
            except (TypeError, ValueError):
                continue
            if not clean_pts or (abs(x_val - clean_pts[-1][0]) > 1e-9 or abs(y_val - clean_pts[-1][1]) > 1e-9):
                clean_pts.append((x_val, y_val))
    if len(clean_pts) < 2:
        return None, 0.0
    try:
        base_sta = float(alignment.get('base_station') or 0.0)
    except (TypeError, ValueError):
        base_sta = 0.0
    try:
        line = LineString(clean_pts)
        if line is None or line.is_empty or line.length <= 1e-9:
            return None, base_sta
        return line, base_sta
    except Exception:
        return None, base_sta

def _project_loop_station_span(loop_pts, align_line, base_sta: float) -> Tuple[float, float]:
    dists = [base_sta + float(align_line.project(Point(float(p[0]), float(p[1])))) for p in loop_pts]
    return min(dists), max(dists)


def compute_corridor_intersections(
    records: List[Dict[str, Any]],
    corridor_rings: List[List[Tuple[float, float]]],
    min_piece_area: float = 0.10,
    whole_lot_rem_tol: float = 0.50,
    alignment: Optional[Dict[str, Any]] = None,
    candidate_buffer: float = 0.0,
) -> Dict[str, Any]:
    align_line, align_base_sta = _build_alignment_line(alignment)
    corridor_union, angle_lines = build_corridor_union(corridor_rings)
    if corridor_union is None or corridor_union.is_empty:
        return {'affected': [], 'unaffected': records}
    broad_corridor = corridor_union.buffer(candidate_buffer) if candidate_buffer and candidate_buffer > 1e-6 else None
    affected: List[Dict[str, Any]] = []
    unaffected: List[Dict[str, Any]] = []

    for rec in records:
        lot_poly = make_valid(Polygon(rec['Ring']))
        tot_area = lot_poly.area
        inter = lot_poly.intersection(corridor_union)
        aff_area = inter.area if not inter.is_empty else 0.0
        if aff_area < min_piece_area:
            if broad_corridor is not None and lot_poly.intersects(broad_corridor):
                inter = lot_poly.intersection(broad_corridor)
                aff_area = 0.0
            else:
                unaffected.append(rec)
                continue

        aff_loops, island_labels, pc_cnt = _extract_aff_loops_and_labels(inter, angle_lines, min_piece_area)
        tot_round = round_half_up(tot_area)
        aff_round = round_half_up(aff_area)
        exact_rem = max(0.0, tot_area - aff_area)
        remarks: List[str] = []
        highlight = False

        start_sta_str = ''
        end_sta_str = ''
        min_sta_m = None
        max_sta_m = None
        if align_line is not None and aff_loops:
            spans = [_project_loop_station_span(lp, align_line, align_base_sta) for lp in aff_loops if len(lp) >= 3]
            if spans:
                spans_sorted = sorted(spans, key=lambda s: (s[0], s[1]))
                min_sta_m = min(s[0] for s in spans_sorted)
                max_sta_m = max(s[1] for s in spans_sorted)
                start_sta_str = _fmt_station_meters(min_sta_m)
                end_sta_str = _fmt_station_meters(max_sta_m)
                if pc_cnt > 1:
                    part_txts = [
                        f'Part {idx} Sta {_fmt_station_meters(s0)}\u2013{_fmt_station_meters(s1)}'
                        for idx, (s0, s1) in enumerate(spans_sorted, start=1)
                    ]
                    remarks.append(f'Multi-island ({pc_cnt} parts): ' + '; '.join(part_txts))
        elif pc_cnt > 1:
            remarks.append(f'Multi-island ({pc_cnt} parts)')
        if exact_rem < whole_lot_rem_tol:
            if aff_round != tot_round:
                aff_round = tot_round
                highlight = True
                remarks.append(f'WHOLE LOT SNAP (Exact Rem={exact_rem:.2f} sq.m.)')
            rem_round = 0
        else:
            rem_round = max(0, tot_round - aff_round)
            exact_rem_round = round_half_up(exact_rem)
            if rem_round != exact_rem_round:
                highlight = True
                remarks.append(f'PHANTOM REMAINING AREA (Exact={exact_rem:.2f}, Table={rem_round})')

        row = dict(rec)
        row.update({
            'CorridorId': str(rec.get('CorridorId') or 'Main').strip() or 'Main',
            'LotArea': round(tot_area, 3),
            'AffectedArea': round(aff_area, 3),
            'RemainingArea': round(exact_rem, 3),
            'TotRound': tot_round,
            'AffRound': aff_round,
            'RemRound': rem_round,
            'AffLoops': aff_loops,
            'IslandLabels': island_labels,
            'Highlight': highlight,
            'Remarks': '; '.join(remarks),
            'StartSta': start_sta_str,
            'EndSta': end_sta_str,
            'StartStaMeters': round(min_sta_m, 3) if min_sta_m is not None else '',
            'EndStaMeters': round(max_sta_m, 3) if max_sta_m is not None else '',
            'SyncStatus': 'SYNCED',
        })
        affected.append(row)

    return {'affected': affected, 'unaffected': unaffected}



def _rings_shifted(ring_a: Any, ring_b: Any, tol: float = 1e-4) -> bool:
    """Compare two coordinate rings using a fixed 1e-4 m internal guard against formatting noise."""
    if isinstance(ring_a, dict):
        ring_a = ring_a.get('points') or ring_a.get('Points') or []
    if isinstance(ring_b, dict):
        ring_b = ring_b.get('points') or ring_b.get('Points') or []
    if not isinstance(ring_a, list) or not isinstance(ring_b, list):
        return bool(ring_a) != bool(ring_b)
    if len(ring_a) != len(ring_b):
        return True
    for pt_a, pt_b in zip(ring_a, ring_b):
        if not isinstance(pt_a, (list, tuple)) or not isinstance(pt_b, (list, tuple)) or len(pt_a) < 2 or len(pt_b) < 2:
            return True
        if abs(float(pt_a[0]) - float(pt_b[0])) > tol or abs(float(pt_a[1]) - float(pt_b[1])) > tol:
            return True
    return False


def _parent_lot_identity_key(rec: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (
        strip_lot_prefix(rec.get('LotNumber', '')),
        (rec.get('SurveyPlan', '') or '').strip().upper(),
        (rec.get('BlockNumber', '') or '').strip().upper(),
        (rec.get('LotParcelHandle', '') or '').strip().upper(),
    )

def _sync_multi_corridor_priority(
    master_records: List[Dict[str, Any]],
    existing_rows: List[Dict[str, Any]],
    corridor_groups: List[Dict[str, Any]],
    min_piece_area: float,
    whole_lot_rem_tol: float,
    road_shifted: bool,
    alignment: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sorted_grps = sorted(corridor_groups, key=lambda g: int(g.get('priority', g.get('Priority', 999)) or 999))
    effective_slots = []
    cum_union = None
    for s_idx, grp in enumerate(sorted_grps, start=1):
        cid = str(grp.get('corridor_id') or grp.get('CorridorId') or f'Corridor-{s_idx}').strip() or f'Corridor-{s_idx}'
        raw_poly, grp_angles = build_corridor_union(grp.get('rings') or grp.get('corridor_rings') or [])
        if raw_poly is None or raw_poly.is_empty:
            continue
        eff_poly = make_valid(raw_poly.difference(cum_union)) if cum_union is not None else raw_poly
        cum_union = unary_union([cum_union, raw_poly]) if cum_union is not None else raw_poly
        if eff_poly is not None and not eff_poly.is_empty and eff_poly.area >= 0.01:
            aln_line, aln_base = _build_alignment_line(alignment, cid)
            effective_slots.append((cid, s_idx, eff_poly, grp_angles, aln_line, aln_base))

    idx = LotDatabaseIndex(master_records)
    existing_by_lot_corr: Dict[Tuple[str, str, str, str, str], Dict[str, Any]] = {}
    moved_lots_set = set()
    retained_orphan: List[Dict[str, Any]] = []
    for row in existing_rows:
        cid = str(row.get('CorridorId') or 'Main').strip() or 'Main'
        m = idx.lookup(row.get('LotNumber', ''), row.get('SurveyPlan', ''), row.get('BlockNumber', ''), row.get('LotParcelHandle', ''), row.get('ID', ''))
        if not m:
            orphan = dict(row)
            orphan['CorridorId'] = cid
            orphan['Remarks'] = _merge_qc_remarks(orphan.get('Remarks') or '')
            orphan['SyncStatus'] = 'NOT_IN_LOTDB_RETAINED'
            retained_orphan.append(orphan)
            continue
        lkey = _parent_lot_identity_key(m)
        existing_by_lot_corr[(lkey[0], lkey[1], lkey[2], lkey[3], cid.upper())] = row
        if _rings_shifted(row.get('Ring', []), m.get('Ring', []), tol=1e-4):
            lot_clean = strip_lot_prefix(str(m.get('LotNumber', '') or ''))
            srv = str(m.get('SurveyPlan', '') or '').strip()
            moved_lots_set.add(f'Lot {lot_clean} ({srv})' if srv else f'Lot {lot_clean}')

    synced: List[Dict[str, Any]] = list(retained_orphan)
    eff_min = max(0.01, float(min_piece_area or 0.0))

    for m in master_records:
        lot_poly = make_valid(Polygon(m['Ring']))
        tot_area = lot_poly.area
        lkey = _parent_lot_identity_key(m)
        hits = []
        for cid, prio, eff_poly, grp_angles, aln_line, aln_base in effective_slots:
            inter = lot_poly.intersection(eff_poly)
            aff_area = inter.area if not inter.is_empty else 0.0
            if aff_area >= eff_min:
                hits.append((cid, prio, inter, aff_area, grp_angles, aln_line, aln_base))

        if not hits:
            for ex_k, ex_row in existing_by_lot_corr.items():
                if ex_k[:4] == lkey:
                    no_aff = dict(m)
                    for mk in ('Claimant', 'Owner', 'Barangay', 'Municipality', 'Province', 'TctNo', 'TaxDecNo'):
                        if not str(no_aff.get(mk, '') or '').strip() and str(ex_row.get(mk, '') or '').strip():
                            no_aff[mk] = str(ex_row.get(mk, '')).strip()
                    no_aff.update({
                        'CorridorId': str(ex_row.get('CorridorId') or 'Main').strip() or 'Main',
                        'LotArea': round(tot_area, 3), 'AffectedArea': 0.0, 'TotalAffectedArea': 0.0,
                        'RemainingArea': round(tot_area, 3), 'TotRound': round_half_up(tot_area),
                        'AffRound': 0, 'RemRound': round_half_up(tot_area), 'AffLoops': [], 'IslandLabels': [],
                        'Highlight': False, 'Remarks': '', 'SyncStatus': 'NO_LONGER_AFFECTED',
                    })
                    synced.append(no_aff)
            continue

        comb_aff = sum(h[3] for h in hits)
        true_rem = max(0.0, tot_area - comb_aff)
        tot_r = round_half_up(tot_area)
        aff_rs = [round_half_up(h[3]) for h in hits]
        snapped = False
        phantom = False
        if true_rem < whole_lot_rem_tol:
            if sum(aff_rs) != tot_r:
                best_i = max(range(len(hits)), key=lambda ii: hits[ii][3])
                aff_rs[best_i] = max(0, aff_rs[best_i] + (tot_r - sum(aff_rs)))
                snapped = True
            rem_r = 0
        else:
            rem_r = max(0, tot_r - sum(aff_rs))
            if rem_r != round_half_up(true_rem):
                phantom = True

        mc_tag = f"MULTI-CORRIDOR ({' + '.join(h[0] for h in hits)}; Total Aff={comb_aff:.2f} sq.m.)" if len(hits) > 1 else ''
        for h_i, (cid, prio, inter, aff_area, grp_angles, aln_line, aln_base) in enumerate(hits):
            ex_k = (lkey[0], lkey[1], lkey[2], lkey[3], cid.upper())
            ex_row = existing_by_lot_corr.get(ex_k)
            updated = dict(m)
            if ex_row is not None:
                for mk in ('Claimant', 'Owner', 'Barangay', 'Municipality', 'Province', 'TctNo', 'TaxDecNo'):
                    if not str(updated.get(mk, '') or '').strip() and str(ex_row.get(mk, '') or '').strip():
                        updated[mk] = str(ex_row.get(mk, '')).strip()
                lot_moved = _rings_shifted(ex_row.get('Ring', []), m.get('Ring', []), tol=1e-4)
                tag = 'LOT_REPOSITIONED' if lot_moved else ('ROAD_SHIFTED' if road_shifted else 'SYNCED_FROM_LOTDB')
            else:
                tag = 'NEWLY_AFFECTED'
            aff_loops, island_labels, pc_cnt = _extract_aff_loops_and_labels(inter, grp_angles, eff_min)
            qc_notes = []
            if mc_tag:
                qc_notes.append(mc_tag)
            if pc_cnt > 1:
                qc_notes.append(f'MULTI-ISLAND ({pc_cnt} pcs)')
            if snapped:
                qc_notes.append(f'WHOLE LOT SNAP (Exact Rem={true_rem:.2f} sq.m.)')
            if phantom:
                qc_notes.append(f'PHANTOM REMAINING AREA (Exact={true_rem:.2f}, Table={rem_r})')
            start_sta_str, end_sta_str = '', ''
            if aln_line is not None and aff_loops:
                spans = [_project_loop_station_span(lp, aln_line, aln_base) for lp in aff_loops if len(lp) >= 3]
                if spans:
                    start_sta_str = _fmt_station_meters(min(s[0] for s in spans))
                    end_sta_str = _fmt_station_meters(max(s[1] for s in spans))
            updated.update({
                'CorridorId': cid, 'CorridorPriority': prio,
                'LotArea': round(tot_area, 3), 'AffectedArea': round(aff_area, 3),
                'TotalAffectedArea': round(comb_aff, 3), 'RemainingArea': round(true_rem, 3),
                'TotRound': tot_r, 'AffRound': aff_rs[h_i], 'RemRound': rem_r,
                'AffLoops': aff_loops, 'IslandLabels': island_labels,
                'StartSta': start_sta_str, 'EndSta': end_sta_str,
                'Highlight': snapped or phantom, 'Remarks': _merge_qc_remarks(*qc_notes), 'SyncStatus': tag,
            })
            synced.append(updated)

    return {'records': synced, 'moved_lots': sorted(moved_lots_set), 'road_shifted': road_shifted}

def sync_parcellary_db(
    master_records: List[Dict[str, Any]],
    existing_rows: List[Dict[str, Any]],
    corridor_rings: List[List[Tuple[float, float]]],
    min_piece_area: float = 0.10,
    whole_lot_rem_tol: float = 0.50,
    prev_corridor_rings: Optional[List[List[Tuple[float, float]]]] = None,
    corridor_groups: Optional[List[Dict[str, Any]]] = None,
    alignment: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    idx = LotDatabaseIndex(master_records)
    corridor_union, angle_lines = build_corridor_union(corridor_rings)

    road_shifted = False
    if prev_corridor_rings is not None and corridor_rings:
        if len(prev_corridor_rings) != len(corridor_rings):
            road_shifted = True
        else:
            for r_old, r_new in zip(prev_corridor_rings, corridor_rings):
                if _rings_shifted(r_old, r_new, tol=1e-4):
                    road_shifted = True
                    break

    if isinstance(corridor_groups, list) and len(corridor_groups) > 0:
        return _sync_multi_corridor_priority(
            master_records, existing_rows, corridor_groups,
            min_piece_area, whole_lot_rem_tol, road_shifted, alignment
        )

    synced: List[Dict[str, Any]] = []
    moved_lots: List[str] = []
    matched_keys = set()

    for row in existing_rows:
        m = idx.lookup(
            row.get('LotNumber', ''),
            row.get('SurveyPlan', ''),
            row.get('BlockNumber', ''),
            row.get('LotParcelHandle', ''),
            row.get('ID', ''),
        )
        if not m:
            updated = dict(row)
            updated['Remarks'] = _merge_qc_remarks(updated.get('Remarks') or '')
            updated['SyncStatus'] = 'NOT_IN_LOTDB_RETAINED'
            synced.append(updated)
            continue

        m_key = (
            strip_lot_prefix(m.get('LotNumber', '')),
            (m.get('SurveyPlan', '') or '').strip().upper(),
            (m.get('BlockNumber', '') or '').strip().upper(),
            (m.get('LotParcelHandle', '') or '').strip().upper(),
        )
        matched_keys.add(m_key)

        lot_moved = _rings_shifted(row.get('Ring', []), m.get('Ring', []), tol=1e-4)
        if lot_moved:
            lot_clean = strip_lot_prefix(str(m.get('LotNumber', '') or ''))
            srv = str(m.get('SurveyPlan', '') or '').strip()
            moved_lots.append(f'Lot {lot_clean} ({srv})' if srv else f'Lot {lot_clean}')

        if not lot_moved and not road_shifted and corridor_union is None:
            synced.append(dict(row))
            continue

        lot_poly = make_valid(Polygon(m['Ring']))
        tot_area = lot_poly.area
        inter = lot_poly.intersection(corridor_union) if corridor_union is not None else Polygon()
        aff_area = inter.area if not inter.is_empty else 0.0

        updated = dict(m)
        tag = 'LOT_REPOSITIONED' if lot_moved else ('ROAD_SHIFTED' if road_shifted else 'SYNCED_FROM_LOTDB')
        for _meta_k in ('Claimant', 'Owner', 'Barangay', 'Municipality', 'Province', 'TctNo', 'TaxDecNo'):
            if not str(updated.get(_meta_k, '') or '').strip():
                _old_v = str(row.get(_meta_k, '') or '').strip()
                if _old_v:
                    updated[_meta_k] = _old_v

        if aff_area < min_piece_area:
            rem_area = tot_area
            updated.update({
                'LotArea': round(tot_area, 3),
                'AffectedArea': 0.0,
                'RemainingArea': round(rem_area, 3),
                'TotRound': round_half_up(tot_area),
                'AffRound': 0,
                'RemRound': round_half_up(rem_area),
                'AffLoops': [],
                'IslandLabels': [],
                'Highlight': False,
                'Remarks': '',
                'SyncStatus': 'NO_LONGER_AFFECTED',
            })
        else:
            rem_area = max(0.0, tot_area - aff_area)
            tot_r = round_half_up(tot_area)
            aff_r = round_half_up(aff_area)
            aff_loops, island_labels, pc_cnt = _extract_aff_loops_and_labels(inter, angle_lines, min_piece_area)
            qc_notes: List[str] = []
            hi = False
            if pc_cnt > 1:
                qc_notes.append(f'MULTI-ISLAND ({pc_cnt} pcs)')
            if rem_area < whole_lot_rem_tol:
                if aff_r != tot_r:
                    aff_r = tot_r
                    hi = True
                    qc_notes.append(f'WHOLE LOT SNAP (Exact Rem={rem_area:.2f} sq.m.)')
                rem_r = 0
            else:
                rem_r = max(0, tot_r - aff_r)
                if rem_r != round_half_up(rem_area):
                    hi = True
                    qc_notes.append(f'PHANTOM REMAINING AREA (Exact={rem_area:.2f}, Table={rem_r})')
            updated.update({
                'LotArea': round(tot_area, 3),
                'AffectedArea': round(aff_area, 3),
                'RemainingArea': round(rem_area, 3),
                'TotRound': tot_r,
                'AffRound': aff_r,
                'RemRound': rem_r,
                'AffLoops': aff_loops,
                'IslandLabels': island_labels,
                'Highlight': hi,
                'Remarks': _merge_qc_remarks(*qc_notes),
                'SyncStatus': tag,
            })
        synced.append(updated)

    clip_new = compute_corridor_intersections(master_records, corridor_rings, min_piece_area, whole_lot_rem_tol)
    for new_r in clip_new['affected']:
        k = (
            strip_lot_prefix(new_r.get('LotNumber', '')),
            (new_r.get('SurveyPlan', '') or '').strip().upper(),
            (new_r.get('BlockNumber', '') or '').strip().upper(),
            (new_r.get('LotParcelHandle', '') or '').strip().upper(),
        )
        if k not in matched_keys:
            nr = dict(new_r)
            nr['Remarks'] = _merge_qc_remarks(nr.get('Remarks') or '')
            nr['SyncStatus'] = 'NEWLY_AFFECTED'
            synced.append(nr)

    return {'records': synced, 'moved_lots': moved_lots, 'road_shifted': road_shifted}


def resolve_selected_lots(
    records: List[Dict[str, Any]],
    selected_items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Shared 3-tier resolver (prefix normalization + custom delimiter tail + (X, Y) spatial fallback)."""
    polys: List[Tuple[int, Dict[str, Any], Optional[Any], Tuple[float, float]]] = []
    for idx_i, r in enumerate(records):
        ring = r.get('Ring') or []
        poly = make_valid(Polygon(ring)) if len(ring) >= 3 else None
        if poly is not None and poly.is_empty:
            poly = None
        cen = r.get('Centroid')
        if isinstance(cen, (list, tuple)) and len(cen) >= 2:
            cxy = (float(cen[0]), float(cen[1]))
        elif poly is not None:
            pc = poly.centroid
            cxy = (pc.x, pc.y)
        else:
            cxy = (0.0, 0.0)
        polys.append((idx_i, r, poly, cxy))

    def _pick_by_point(candidates: List[Tuple[int, Dict[str, Any], Optional[Any], Tuple[float, float]]], pt_xy: Optional[Tuple[float, float]]):
        if len(candidates) == 1 or pt_xy is None:
            return candidates[0]
        pt = Point(pt_xy[0], pt_xy[1])
        inside = [c for c in candidates if c[2] is not None and c[2].buffer(0.05).contains(pt)]
        if inside:
            return inside[0]
        return min(candidates, key=lambda c: math.hypot(c[3][0] - pt_xy[0], c[3][1] - pt_xy[1]))

    matched_indices: List[int] = []
    seen_idx = set()
    resolution_notes: List[str] = []
    unmatched: List[str] = []

    for item in selected_items:
        raw_text = str(item.get('LotNumber', '') or item.get('Text', '') or '').strip()
        srv_filter = str(item.get('SurveyPlan', '') or '').strip().upper()
        x_val = item.get('X')
        y_val = item.get('Y')
        pt_xy = (float(x_val), float(y_val)) if (x_val is not None and y_val is not None) else None

        norm_lot = strip_lot_prefix(raw_text)
        chosen = None
        tier_used = 0

        # Tier 1: Standard prefix normalization on both DB and CAD text
        t1_cands = []
        for entry in polys:
            r = entry[1]
            r_lot = strip_lot_prefix(r.get('LotNumber', '') or r.get('LOT NO.', ''))
            r_srv = str(r.get('SurveyPlan', '') or r.get('SURVEY NO.', '') or '').strip().upper()
            if r_lot == norm_lot and (not srv_filter or r_srv == srv_filter):
                t1_cands.append(entry)
        if t1_cands:
            chosen = _pick_by_point(t1_cands, pt_xy)
            tier_used = 1

        # Tier 2: Custom prefix / delimiter tail (e.g. "S1-2877", "BRGYA_2877") verified by (X, Y)
        if chosen is None and raw_text:
            up_raw = re.sub(r'\s*\([^)]*\)\s*$', '', raw_text.upper()).strip()
            t2_cands = []
            for entry in polys:
                r = entry[1]
                r_lot = strip_lot_prefix(r.get('LotNumber', '') or r.get('LOT NO.', ''))
                if not r_lot:
                    continue
                if re.search(rf'(?:^|[\s\-_:/]){re.escape(r_lot)}$', up_raw):
                    t2_cands.append(entry)
            if t2_cands:
                if pt_xy is not None:
                    pt = Point(pt_xy[0], pt_xy[1])
                    inside = [c for c in t2_cands if c[2] is not None and c[2].buffer(0.5).contains(pt)]
                    if inside:
                        chosen = inside[0]
                        tier_used = 2
                    else:
                        nearest = min(t2_cands, key=lambda c: math.hypot(c[3][0] - pt_xy[0], c[3][1] - pt_xy[1]))
                        if math.hypot(nearest[3][0] - pt_xy[0], nearest[3][1] - pt_xy[1]) <= 50.0:
                            chosen = nearest
                            tier_used = 2
                elif len(t2_cands) == 1:
                    chosen = t2_cands[0]
                    tier_used = 2

        # Tier 3: Spatial Point-in-Polygon fallback
        if chosen is None and pt_xy is not None:
            pt = Point(pt_xy[0], pt_xy[1])
            inside = [c for c in polys if c[2] is not None and c[2].buffer(0.05).contains(pt)]
            if inside:
                chosen = inside[0]
                tier_used = 3
            elif polys:
                nearest = min(polys, key=lambda c: c[2].distance(pt) if c[2] is not None else float('inf'))
                if nearest[2] is not None and nearest[2].distance(pt) <= 5.0:
                    chosen = nearest
                    tier_used = 3

        if chosen is not None:
            c_idx, c_rec = chosen[0], chosen[1]
            chosen_parent = _parent_lot_identity_key(c_rec)
            sibling_indices = [e[0] for e in polys if _parent_lot_identity_key(e[1]) == chosen_parent]
            if c_idx not in sibling_indices:
                sibling_indices.insert(0, c_idx)
            for s_idx in sibling_indices:
                if s_idx not in seen_idx:
                    seen_idx.add(s_idx)
                    matched_indices.append(s_idx)
            if tier_used in (2, 3):
                c_lot = strip_lot_prefix(c_rec.get('LotNumber', ''))
                c_srv = str(c_rec.get('SurveyPlan', '') or '').strip()
                lbl = f'Lot {c_lot} ({c_srv})' if c_srv else f'Lot {c_lot}'
                resolution_notes.append(f'Matched "{raw_text}" -> {lbl} (Tier {tier_used})')
        else:
            unmatched.append(f'{raw_text}:{srv_filter}' if srv_filter else (raw_text or '(unnamed)'))

    return {
        'records': sort_records([records[i] for i in matched_indices]),
        'resolution_notes': resolution_notes,
        'unmatched_lots': unmatched,
    }


def match_affected_lot_parcels(
    lot_db_records: List[Dict[str, Any]],
    parcellary_rows: List[Dict[str, Any]],
    selected_keys: Optional[List[Tuple[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Match affected lots by (LotNumber + optional SurveyPlan) against _LotParcelDB for sketch plans / migration."""
    idx = LotDatabaseIndex(lot_db_records)
    allowed_pairs = {(strip_lot_prefix(l), (s or '').strip().upper()) for l, s in selected_keys if (s or '').strip()} if selected_keys else set()
    allowed_lots_only = {strip_lot_prefix(l) for l, s in selected_keys if not (s or '').strip()} if selected_keys else set()
    has_filter = selected_keys is not None
    matched: List[Dict[str, Any]] = []

    for row in parcellary_rows:
        lot_no = row.get('LotNumber', '') or row.get('LOT NO.', '')
        srv_no = row.get('SurveyPlan', '') or row.get('SURVEY NO.', '')
        lot_k = strip_lot_prefix(lot_no)
        srv_k = (srv_no or '').strip().upper()
        if has_filter:
            if (lot_k, srv_k) not in allowed_pairs and lot_k not in allowed_lots_only:
                continue

        rec = idx.lookup(
            lot_no,
            survey_plan=srv_no,
            block_no=row.get('BlockNumber', ''),
            handle=row.get('LotParcelHandle', ''),
            lot_id=row.get('ID', ''),
        )
        merged = dict(rec) if rec else dict(row)
        for k in ('AffectedArea', 'RemainingArea', 'TotRound', 'AffRound', 'RemRound', 'AffLoops', 'IslandLabels', 'Remarks'):
            if k in row and row[k] not in (None, ''):
                merged[k] = row[k]
        merged['MatchedInLotParcelDB'] = rec is not None
        matched.append(merged)

    return sort_records(matched)


def write_parcellary_outputs(
    db_path: str,
    affected_rows: List[Dict[str, Any]],
    unaffected_rows: List[Dict[str, Any]],
    output_dir: Optional[str] = None,
    corridor_rings: Optional[List[Any]] = None,
    road_layer: str = 'C-ROAD-ASSM',
    corridors: Optional[List[Any]] = None,
) -> Dict[str, str]:
    base_dir = output_dir or (os.path.dirname(db_path) or '.')
    os.makedirs(base_dir, exist_ok=True)
    base_stem = re.sub(r'(_LOTPARCELDB|_PARCELLARYDB)+$', '', os.path.splitext(os.path.basename(db_path))[0], flags=re.IGNORECASE)
    prefix = os.path.join(base_dir, base_stem or 'Parcellary')

    parcellary_db_path = f'{prefix}_ParcellaryDB.txt'
    csv_path = f'{prefix}_ParcellaryTable.csv'
    unaff_csv_path = f'{prefix}_UnaffectedLots.csv'

    db_headers = [
        'ID', 'LotParcelHandle', 'CorridorId', 'LotNumber', 'BlockNumber', 'SurveyPlan', 'TctNo', 'TaxDecNo',
        'Claimant', 'Owner', 'Barangay', 'Municipality', 'Province', 'Island',
        'LotArea', 'AffectedArea', 'TotalAffectedArea', 'RemainingArea', 'TotRound', 'AffRound', 'RemRound',
        'StartSta', 'EndSta', 'RowSide',
        'Highlight', 'Remarks', 'SyncStatus', 'Coordinates', 'AffLoopsJson', 'IslandLabelsJson'
    ]
    with open(parcellary_db_path, 'w', encoding='utf-8', newline='') as f:
        f.write('|'.join(db_headers) + '\n')
        for r in affected_rows:
            ring_pts = r.get('Ring') or []
            coords_str = ' '.join(f'{float(p[0]):.4f},{float(p[1]):.4f}' for p in ring_pts if isinstance(p, (list, tuple)) and len(p) >= 2)
            aff_loops_json = json.dumps(r.get('AffLoops') or [], separators=(',', ':'))
            isl_lbls_json = json.dumps(r.get('IslandLabels') or [], separators=(',', ':'))
            vals = []
            for h in db_headers:
                if h == 'Coordinates':
                    vals.append(coords_str)
                elif h == 'AffLoopsJson':
                    vals.append(aff_loops_json)
                elif h == 'IslandLabelsJson':
                    vals.append(isl_lbls_json)
                elif h == 'CorridorId':
                    vals.append(str(r.get('CorridorId') or 'Main').replace('|', '/').strip())
                elif h == 'Highlight':
                    vals.append('True' if r.get('Highlight') else 'False')
                else:
                    v = r.get(h, '')
                    vals.append('' if v is None else str(v).replace('|', '/').replace('\r', ' ').replace('\n', ' '))
            f.write('|'.join(vals) + '\n')

    csv_headers = [
        'CORRIDOR', 'LOT NO.', 'SURVEY NO.', 'CLAIMANT', 'TOTAL AREA (Sq.m.)',
        'AFFECTED AREA (Sq.m.)', 'REMAINING AREA (Sq.m.)', 'START STA.', 'END STA.', 'ROW SIDE',
        'BARANGAY', 'CITY/MUN.', 'PROVINCE', 'REMARKS'
    ]
    table_affected_rows = [
        r for r in affected_rows
        if str(r.get('SyncStatus', '') or '').strip().upper() != 'NO_LONGER_AFFECTED'
        and float(r.get('AffectedArea', 0.0) or 0.0) > 0.0
        and int(r.get('AffRound', 0) or 0) > 0
    ]
    active_parent_keys = {_parent_lot_identity_key(r) for r in table_affected_rows}
    seen_unaff_keys = {_parent_lot_identity_key(r) for r in unaffected_rows}
    moved_to_unaff = []
    for r in affected_rows:
        is_inactive = (
            str(r.get('SyncStatus', '') or '').strip().upper() == 'NO_LONGER_AFFECTED'
            or float(r.get('AffectedArea', 0.0) or 0.0) <= 0.0
            or int(r.get('AffRound', 0) or 0) <= 0
        )
        pk = _parent_lot_identity_key(r)
        if is_inactive and pk not in active_parent_keys and pk not in seen_unaff_keys:
            seen_unaff_keys.add(pk)
            moved_to_unaff.append(r)

    with open(csv_path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(csv_headers)
        for r in table_affected_rows:
            w.writerow([
                r.get('CorridorId') or 'Main',
                r.get('LotNumber', ''),
                r.get('SurveyPlan', ''),
                r.get('Claimant') or r.get('Owner', ''),
                r.get('TotRound', 0),
                r.get('AffRound', 0),
                r.get('RemRound', 0),
                r.get('StartSta', ''),
                r.get('EndSta', ''),
                r.get('RowSide', ''),
                r.get('Barangay', ''),
                r.get('Municipality', ''),
                r.get('Province', ''),
                r.get('Remarks', ''),
            ])

    with open(unaff_csv_path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['ID', 'LOT NO.', 'SURVEY NO.', 'BARANGAY', 'CITY/MUN.', 'PROVINCE', 'LOT AREA (Sq.m.)', 'STATUS'])
        for r in unaffected_rows:
            w.writerow([
                r.get('ID', ''),
                r.get('LotNumber', ''),
                r.get('SurveyPlan', ''),
                r.get('Barangay', ''),
                r.get('Municipality', ''),
                r.get('Province', ''),
                r.get('PolyArea', 0.0),
                'UNAFFECTED',
            ])
        for r in moved_to_unaff:
            w.writerow([
                r.get('ID', ''),
                r.get('LotNumber', ''),
                r.get('SurveyPlan', ''),
                r.get('Barangay', ''),
                r.get('Municipality', ''),
                r.get('Province', ''),
                r.get('LotArea', r.get('PolyArea', 0.0)),
                str(r.get('SyncStatus', '') or 'NO_LONGER_AFFECTED'),
            ])

    qc_xlsx_path = f'{prefix}_QC_Remarks.xlsx'
    try:
        import pandas as pd
        diag = analyze_diagnostics(affected_rows)
        def _audit_row(r):
            exact_tot = round(float(r.get('LotArea', 0.0) or 0.0), 4)
            exact_aff = round(float(r.get('AffectedArea', 0.0) or 0.0), 4)
            exact_rem = round(float(r.get('RemainingArea', 0.0) or 0.0), 4)
            tot_r = int(r.get('TotRound', 0) or 0)
            aff_r = int(r.get('AffRound', 0) or 0)
            rem_r = int(r.get('RemRound', 0) or 0)
            return {
                'CORRIDOR': r.get('CorridorId') or 'Main',
                'LOT NO.': r.get('LotNumber', ''),
                'SURVEY NO.': r.get('SurveyPlan', ''),
                'CLAIMANT': r.get('Claimant') or r.get('Owner', ''),
                'EXACT LOT AREA (Sq.m.)': exact_tot,
                'EXACT AFFECTED AREA (Sq.m.)': exact_aff,
                'EXACT REMAINING AREA (Sq.m.)': exact_rem,
                'ROUNDED TOTAL (Sq.m.)': tot_r,
                'ROUNDED AFFECTED (Sq.m.)': aff_r,
                'ROUNDED REMAINING (Sq.m.)': rem_r,
                'PHANTOM DRIFT (Sq.m.)': round(abs(rem_r - exact_rem), 4),
                'SYNC STATUS': r.get('SyncStatus', ''),
                'REMARKS': r.get('Remarks', ''),
            }

        all_audit_rows = [_audit_row(r) for r in affected_rows]
        remarks_rows = [
            _audit_row(r)
            for r in affected_rows
            if str(r.get('Remarks', '') or '').strip() or r.get('Highlight')
        ]
        island_rows = [
            {
                'OVERLAP COUNT': isl.get('lot_count', 2),
                'OVERLAPPING LOTS': '; '.join(isl.get('lots', [])),
                'ISLAND AREA (Sq.m.)': isl.get('area_sqm', 0.0),
                'CENTROID E': isl.get('centroid', [0.0, 0.0])[0],
                'CENTROID N': isl.get('centroid', [0.0, 0.0])[1],
            }
            for isl in diag.get('overlap_islands', [])
        ]
        empty_audit = [{
            'CORRIDOR': '', 'LOT NO.': '', 'SURVEY NO.': '', 'CLAIMANT': '',
            'EXACT LOT AREA (Sq.m.)': '', 'EXACT AFFECTED AREA (Sq.m.)': '', 'EXACT REMAINING AREA (Sq.m.)': '',
            'ROUNDED TOTAL (Sq.m.)': '', 'ROUNDED AFFECTED (Sq.m.)': '', 'ROUNDED REMAINING (Sq.m.)': '',
            'PHANTOM DRIFT (Sq.m.)': '', 'SYNC STATUS': '', 'REMARKS': 'No records flagged.'
        }]
        with pd.ExcelWriter(qc_xlsx_path, engine='openpyxl') as writer:
            pd.DataFrame(all_audit_rows or empty_audit).to_excel(writer, sheet_name='All_Lots_Audit', index=False)
            pd.DataFrame(remarks_rows or empty_audit).to_excel(writer, sheet_name='Remarks_Lots', index=False)
            pd.DataFrame(diag.get('phantom_affected') or [{'lot': 'None', 'true_total': '', 'true_affected': '', 'true_remaining': '', 'rounded': '', 'drift': ''}]).to_excel(writer, sheet_name='Phantom_Affected', index=False)
            pd.DataFrame(diag.get('overlapping_lots') or [{'lot_a': 'None', 'lot_b': '', 'overlap_sqm': ''}]).to_excel(writer, sheet_name='Overlapping_Lots', index=False)
            pd.DataFrame(island_rows or [{'OVERLAP COUNT': 0, 'OVERLAPPING LOTS': 'None', 'ISLAND AREA (Sq.m.)': '', 'CENTROID E': '', 'CENTROID N': ''}]).to_excel(writer, sheet_name='Overlap_Islands', index=False)
            # Lock geometry/area audit columns and enable worksheet protection
            from openpyxl.styles import Protection
            editable_cols = {'CLAIMANT', 'REMARKS'}
            for sname, ws in writer.sheets.items():
                headers = {
                    col_idx: str(ws.cell(row=1, column=col_idx).value or '').strip().upper()
                    for col_idx in range(1, ws.max_column + 1)
                }
                allow_meta_edits = sname in ('All_Lots_Audit', 'Remarks_Lots')
                for r_idx in range(1, ws.max_row + 1):
                    for c_idx in range(1, ws.max_column + 1):
                        is_editable = (
                            allow_meta_edits
                            and r_idx > 1
                            and headers.get(c_idx, '') in editable_cols
                        )
                        ws.cell(row=r_idx, column=c_idx).protection = Protection(locked=(not is_editable))
                ws.protection.sheet = True
                ws.protection.enable()
    except Exception:
        qc_xlsx_path = ''

    road_json_path = ''
    if corridor_rings:
        road_json_path = f'{prefix}_ParcellaryRoad.json'
        road_payload = {
            'road_layer': road_layer or 'C-ROAD-ASSM',
            'corridor_rings': corridor_rings,
        }
        if corridors:
            road_payload['corridors'] = corridors
        with open(road_json_path, 'w', encoding='utf-8') as rf:
            json.dump(road_payload, rf, indent=2)

    return {
        'parcellary_db': parcellary_db_path,
        'parcellary_csv': csv_path,
        'unaffected_csv': unaff_csv_path,
        'qc_xlsx': qc_xlsx_path,
        'road_json': road_json_path,
    }




class GeomathiksFoundation:
    """Shared foundation adapter so ParcellaryDB and GEOMATHIKS parcel/sketch-plan workflows
    share a single read-only _LotParcelDB.txt loader, composite lookup, sorting, and handoff payload."""

    def __init__(self, lot_db_path: str, parcellary_db_path: str = ""):
        self.lot_db_path = lot_db_path
        self.parcellary_db_path = parcellary_db_path
        self.master_records: List[Dict[str, Any]] = load_lot_parcel_db(lot_db_path) if lot_db_path and os.path.exists(lot_db_path) else []
        self.index = LotDatabaseIndex(self.master_records)

    def resolve_lot_parcel(self, lot_no: str, survey_plan: str = "", block_no: str = "", handle: str = "", lot_id: str = "") -> Optional[Dict[str, Any]]:
        return self.index.lookup(lot_no, survey_plan=survey_plan, block_no=block_no, handle=handle, lot_id=lot_id)

    def build_geomathiks_handoff(
        self,
        parcellary_rows: List[Dict[str, Any]],
        selected_keys: Optional[List[Tuple[str, str]]] = None,
        model_scale_denom: float = 1000.0,
    ) -> List[Dict[str, Any]]:
        matched = match_affected_lot_parcels(self.master_records, parcellary_rows, selected_keys=selected_keys)
        handoff: List[Dict[str, Any]] = []
        for r in matched:
            item = dict(r)
            item["ModelScaleDenom"] = model_scale_denom
            item["ReadyForGeomathiks"] = bool(item.get("Ring"))
            handoff.append(item)
        return handoff




def summarize_lot_records(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return compact summary statistics for lot records without mutating input data."""
    total = len(records)
    missing_brgy = sum(1 for r in records if not str(r.get('Barangay', '') or '').strip())
    missing_muni = sum(1 for r in records if not str(r.get('Municipality', '') or '').strip())
    total_aff = sum(float(r.get('AffectedArea', 0.0) or 0.0) for r in records)
    return {
        'record_count': total,
        'missing_barangay': missing_brgy,
        'missing_municipality': missing_muni,
        'total_affected_area_sqm': round(total_aff, 3),
    }




def _extract_alignment_chain(corridor_rings: Optional[List[Any]]) -> List[Tuple[float, float]]:
    """Extract an ordered 2D alignment chain from corridor_rings for L/R/L-R side tagging."""
    if not corridor_rings:
        return []
    best_chain: List[Tuple[float, float]] = []
    for item in corridor_rings:
        pts_raw = item.get('points') if isinstance(item, dict) else item
        if not isinstance(pts_raw, list):
            continue
        chain: List[Tuple[float, float]] = []
        for p in pts_raw:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                try:
                    x, y = float(p[0]), float(p[1])
                except Exception:
                    continue
                if math.isfinite(x) and math.isfinite(y):
                    if not chain or math.hypot(x - chain[-1][0], y - chain[-1][1]) > 1e-5:
                        chain.append((x, y))
        if len(chain) > len(best_chain):
            best_chain = chain
    return best_chain


def _point_side_lr(px: float, py: float, chain: List[Tuple[float, float]]) -> Optional[str]:
    """Return 'L' or 'R' using 2D cross product against closest alignment segment tangent."""
    if len(chain) < 2:
        return None
    best_d2 = float('inf')
    best_lr: Optional[str] = None
    for i in range(len(chain) - 1):
        ax, ay = chain[i]
        bx, by = chain[i + 1]
        dx, dy = bx - ax, by - ay
        seg_len2 = dx * dx + dy * dy
        if seg_len2 <= 1e-12:
            continue
        t = ((px - ax) * dx + (py - ay) * dy) / seg_len2
        t_clamped = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
        proj_x = ax + t_clamped * dx
        proj_y = ay + t_clamped * dy
        d2 = (px - proj_x) ** 2 + (py - proj_y) ** 2
        if d2 < best_d2:
            best_d2 = d2
            cross = dx * (py - ay) - dy * (px - ax)
            if abs(cross) > 1e-7:
                best_lr = 'L' if cross > 0.0 else 'R'
    return best_lr


def tag_row_sides(affected_rows: List[Dict[str, Any]], corridor_rings: Optional[List[Any]]) -> None:
    """Populate RowSide ('L', 'R', or 'L/R') on affected_rows from corridor alignment geometry."""
    chain = _extract_alignment_chain(corridor_rings)
    if len(chain) < 2:
        return
    for r in affected_rows:
        sides = set()
        aff_loops = r.get('AffLoops') or []
        if isinstance(aff_loops, list) and aff_loops:
            for lp in aff_loops:
                poly = _safe_valid_polygon(lp) if isinstance(lp, list) else None
                if poly is not None and not poly.is_empty:
                    c = poly.centroid
                    s = _point_side_lr(float(c.x), float(c.y), chain)
                    if s:
                        sides.add(s)
        if not sides:
            ring = r.get('Ring') or []
            poly = _safe_valid_polygon(ring) if isinstance(ring, list) else None
            if poly is not None and not poly.is_empty:
                c = poly.centroid
                s = _point_side_lr(float(c.x), float(c.y), chain)
                if s:
                    sides.add(s)
        if sides:
            r['RowSide'] = 'L/R' if len(sides) > 1 else next(iter(sides))

def analyze_diagnostics(
    affected_rows: List[Dict[str, Any]],
    threshold_sqm: float = 0.10,
) -> Dict[str, Any]:
    """Check phantom affected areas, true interior overlaps (ignoring shared corners/edges), and remarks."""
    phantom: List[Dict[str, Any]] = []
    remarks_list: List[Dict[str, Any]] = []
    overlaps: List[Dict[str, Any]] = []
    polys: List[Tuple[int, str, Any]] = []

    aff_sum_by_parent: Dict[Tuple[str, str, str, str], int] = {}
    for _r in affected_rows:
        _pk = _parent_lot_identity_key(_r)
        aff_sum_by_parent[_pk] = aff_sum_by_parent.get(_pk, 0) + int(_r.get("AffRound", 0) or 0)
    seen_poly_parents = set()
    for idx, r in enumerate(affected_rows):
        lot_label = f"{r.get('LotNumber', '')} ({r.get('SurveyPlan', '')})".strip()
        pk = _parent_lot_identity_key(r)
        tot_true = float(r.get("LotArea", 0.0) or 0.0)
        aff_true = float(r.get("AffectedArea", 0.0) or 0.0)
        rem_true = float(r.get("RemainingArea", 0.0) or 0.0)
        tot_rnd = int(r.get("TotRound", 0) or 0)
        aff_rnd = int(r.get("AffRound", 0) or 0)
        rem_rnd = int(r.get("RemRound", 0) or 0)
        comb_aff_rnd = aff_sum_by_parent.get(pk, aff_rnd)

        rem_exact_rnd = round_half_up(rem_true)
        drift = max(abs((comb_aff_rnd + rem_rnd) - tot_rnd), abs(rem_rnd - rem_exact_rnd))
        if drift >= 1 or (aff_rnd > 0 and aff_true < threshold_sqm):
            phantom.append({
                "lot": lot_label,
                "true_total": round(tot_true, 3),
                "true_affected": round(aff_true, 3),
                "true_remaining": round(rem_true, 3),
                "rounded": f"{tot_rnd}/{aff_rnd}/{rem_rnd}",
                "drift": drift,
            })

        rem_str = str(r.get("Remarks", "") or "").strip()
        if rem_str:
            remarks_list.append({"lot": lot_label, "remarks": rem_str})

        ring = r.get("Ring") or []
        if len(ring) >= 3 and pk not in seen_poly_parents:
            seen_poly_parents.add(pk)
            p = make_valid(Polygon(ring)).buffer(0)
            if not p.is_empty and p.area > 1e-4:
                polys.append((idx, lot_label, p))

    overlap_min_area = 0.05
    overlap_tol = overlap_min_area
    island_min_area = overlap_min_area
    involved_indices = set()
    for i in range(len(polys)):
        idx1, n1, p1 = polys[i]
        minx1, miny1, maxx1, maxy1 = p1.bounds
        for j in range(i + 1, len(polys)):
            idx2, n2, p2 = polys[j]
            minx2, miny2, maxx2, maxy2 = p2.bounds
            if maxx1 < minx2 or maxx2 < minx1 or maxy1 < miny2 or maxy2 < miny1:
                continue
            if not p1.intersects(p2):
                continue
            try:
                ov = p1.intersection(p2)
            except Exception:
                ov = p1.buffer(0).intersection(p2.buffer(0))
            ov_area = float(getattr(ov, "area", 0.0) or 0.0)
            if not ov.is_empty and ov_area >= island_min_area:
                involved_indices.add(idx1)
                involved_indices.add(idx2)
                overlaps.append({
                    "lot_a": n1,
                    "lot_b": n2,
                    "overlap_sqm": round(ov_area, 3),
                })
                for k_idx, partner in ((idx1, n2), (idx2, n1)):
                    row_ref = affected_rows[k_idx]
                    row_ref["Highlight"] = True
                    row_ref["Remarks"] = _merge_qc_remarks(
                        row_ref.get("Remarks") or "",
                        f"OVERLAP WITH {partner} ({ov_area:.2f} sq.m.)",
                    )

    # Compute exact disjoint N-way overlap islands (2, 3, or more overlapping lots)
    overlap_islands: List[Dict[str, Any]] = []
    if involved_indices:
        from shapely.ops import polygonize
        involved_polys = [(idx, name, poly) for idx, name, poly in polys if idx in involved_indices]
        boundaries = [p.boundary for _, _, p in involved_polys if not p.is_empty]
        if boundaries:
            noded = unary_union(boundaries)
            for face in polygonize(noded):
                if face.is_empty or face.area < overlap_tol:
                    continue
                rep = face.representative_point()
                owners = [name for _, name, p in involved_polys if p.contains(rep)]
                if len(owners) >= 2:
                    ring = [[round(x, 4), round(y, 4)] for x, y in list(face.exterior.coords)[:-1]]
                    if len(ring) >= 3:
                        overlap_islands.append({
                            "lot_count": len(owners),
                            "lots": owners,
                            "area_sqm": round(face.area, 3),
                            "centroid": [round(rep.x, 4), round(rep.y, 4)],
                            "ring": ring,
                        })
            overlap_islands.sort(key=lambda x: (-x["lot_count"], -x["area_sqm"]))

    return {
        "threshold_sqm": threshold_sqm,
        "phantom_count": len(phantom),
        "phantom_affected": phantom,
        "overlap_count": len(overlaps),
        "overlapping_lots": overlaps,
        "overlap_island_count": len(overlap_islands),
        "overlap_islands": overlap_islands,
        "remarks_count": len(remarks_list),
        "remarks_lots": remarks_list,
    }

def cli_main() -> None:
    if len(sys.argv) < 2:
        print('Usage: parcellary_engine.py <request_json_path>')
        sys.exit(1)
    with open(sys.argv[1], 'r', encoding='utf-8') as f:
        req = json.load(f)

    action = req.get('action', 'clip')
    sort_specs = req.get('sort_specs')
    records = load_lot_parcel_db(req['db_path']) if req.get('db_path') else []

    if action == 'index':
        payload: Dict[str, Any] = {'count': len(records), 'records': sort_records(records, sort_specs)}
    elif action == 'sort':
        payload = {'records': sort_records(req.get('rows', records), sort_specs)}
    elif action == 'sync':
        sync_out = sync_parcellary_db(
            records,
            req.get('existing_rows', []),
            req.get('corridor_rings', []),
            float(req.get('min_piece_area', 0.10)),
            float(req.get('whole_lot_rem_tol', 0.50)),
            req.get('prev_corridor_rings'),
            req.get('corridor_groups'),
            req.get('alignment'),
        )
        payload = {
            'records': sort_records(sync_out['records'], sort_specs),
            'moved_lots': sync_out['moved_lots'],
            'road_shifted': sync_out['road_shifted'],
        }
    elif action == 'match_parcels':
        par_rows = req.get('parcellary_rows', [])
        if not par_rows and req.get('parcellary_db_path'):
            par_rows = load_lot_parcel_db(req['parcellary_db_path'])
        all_matched = match_affected_lot_parcels(records, par_rows, None)
        sel_items = req.get('selected_lots')
        if sel_items:
            res_sel = resolve_selected_lots(all_matched, sel_items)
            payload = {
                'records': res_sel['records'],
                'unmatched_lots': res_sel['unmatched_lots'],
                'resolution_notes': res_sel['resolution_notes'],
            }
        else:
            payload = {'records': all_matched, 'unmatched_lots': [], 'resolution_notes': []}
    elif action == 'resolve_selection':
        cand_rows = req.get('rows', records)
        sel_items = req.get('selected_lots', [])
        payload = resolve_selected_lots(cand_rows, sel_items)
    elif action == 'diagnostics':
        payload = {'diagnostics': analyze_diagnostics(req.get('affected_rows', []), float(req.get('min_piece_area', 0.10)))}
    elif action == 'export_csv':
        aff = sort_records(req.get('affected_rows', []), sort_specs)
        unaff = sort_records(req.get('unaffected_rows', []), sort_specs)
        paths = write_parcellary_outputs(req['db_path'], aff, unaff, req.get('output_dir'), req.get('corridor_rings'), req.get('road_layer', 'C-ROAD-ASSM'), req.get('corridors'))
        diag_exp = analyze_diagnostics(aff, float(req.get('min_piece_area', 0.10)))
        payload = {'affected': aff, 'unaffected': unaff, 'overlap_islands': diag_exp.get('overlap_islands', []), 'outputs': paths}
    else:
        res = compute_corridor_intersections(
            records,
            req.get('corridor_rings', []),
            float(req.get('min_piece_area', 0.10)),
            float(req.get('whole_lot_rem_tol', 0.50)),
            req.get('alignment'),
            float(req.get('candidate_buffer', 0.0) or 0.0),
        )
        sorted_aff = sort_records(res['affected'], sort_specs)
        sorted_unaff = sort_records(res['unaffected'], sort_specs)
        paths = write_parcellary_outputs(req['db_path'], sorted_aff, sorted_unaff, req.get('output_dir'), req.get('corridor_rings'), req.get('road_layer', 'C-ROAD-ASSM'), req.get('corridors')) if req.get('write_outputs', True) else {}
        diag_clip = analyze_diagnostics(sorted_aff, float(req.get('min_piece_area', 0.10)))
        payload = {'affected': sorted_aff, 'unaffected': sorted_unaff, 'overlap_islands': diag_clip.get('overlap_islands', []), 'outputs': paths}

    with open(req['out_path'], 'w', encoding='utf-8') as f:
        json.dump(payload, f, indent=2)


if __name__ == '__main__':
    cli_main()

# === MULTI_ISLAND_SPEC_V1_START ===
def summarize_multi_island_lot(islands, existing_remark="", decimals=2):
    """
    Aggregate clipped encroachment islands belonging to a single parent lot.
    - Sums exact unrounded island areas before rounding once.
    - Sets min_start_sta to max_end_sta across all parts.
    - Formats Remarks as: Multi-island (N parts): Part 1 Sta ...; Part 2 Sta ...
      sorted by ascending Start Station.
    """
    if not islands:
        raise ValueError("summarize_multi_island_lot requires at least one island")

    def _get_start(item):
        for k in ("start_sta", "start_station", "sta_start"):
            if k in item and item[k] is not None:
                return float(item[k])
        return 0.0

    def _get_end(item):
        for k in ("end_sta", "end_station", "sta_end"):
            if k in item and item[k] is not None:
                return float(item[k])
        return _get_start(item)

    def _fmt_sta(item, num_key, text_key):
        if text_key in item and str(item[text_key]).strip():
            return str(item[text_key]).strip()
        val = _get_start(item) if num_key == "start" else _get_end(item)
        km = int(val // 1000)
        rem = val - (km * 1000)
        return f"{km}+{rem:06.2f}"

    exact_total_area = sum(float(item.get("area", 0.0)) for item in islands)
    rounded_total_area = round(exact_total_area, decimals)

    ordered = sorted(islands, key=lambda x: (_get_start(x), _get_end(x)))
    min_start = min(_get_start(x) for x in ordered)
    max_end   = max(_get_end(x) for x in ordered)
    min_start_txt = _fmt_sta(ordered[0], "start", "start_sta_text")
    max_end_item  = max(ordered, key=lambda x: _get_end(x))
    max_end_txt   = _fmt_sta(max_end_item, "end", "end_sta_text")

    count = len(ordered)
    if count > 1:
        parts_str = "; ".join(
            f"Part {idx} Sta {_fmt_sta(item, 'start', 'start_sta_text')}\u2013{_fmt_sta(item, 'end', 'end_sta_text')}"
            for idx, item in enumerate(ordered, start=1)
        )
        multi_remark = f"Multi-island ({count} parts): {parts_str}"
        remark = f"{multi_remark} | {existing_remark.strip()}" if existing_remark and existing_remark.strip() else multi_remark
    else:
        remark = existing_remark.strip() if existing_remark else ""

    largest_island = max(islands, key=lambda x: float(x.get("area", 0.0)))

    return {
        "island_count": count,
        "exact_total_area": exact_total_area,
        "total_area": rounded_total_area,
        "min_start_sta": min_start,
        "max_end_sta": max_end,
        "min_start_sta_text": min_start_txt,
        "max_end_sta_text": max_end_txt,
        "largest_island": largest_island,
        "remarks": remark,
    }


def group_multi_island_records(records, lot_key_field="lot_key", decimals=2):
    """
    Groups per-island encroachment records sharing a non-empty lot_key into one
    consolidated lot record while leaving single-island lots intact.
    """
    grouped = {}
    order = []
    for idx, rec in enumerate(records):
        raw_key = str(rec.get(lot_key_field, "") or "").strip()
        key = raw_key if raw_key else f"__single_{idx}"
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(rec)

    consolidated = []
    for key in order:
        bucket = grouped[key]
        if len(bucket) == 1:
            consolidated.append(bucket[0])
            continue

        base = dict(bucket[0])
        summary = summarize_multi_island_lot(
            bucket,
            existing_remark=str(base.get("remarks", "") or ""),
            decimals=decimals,
        )
        base["area"] = summary["total_area"]
        base["exact_area"] = summary["exact_total_area"]
        base["island_count"] = summary["island_count"]
        base["start_sta"] = summary["min_start_sta"]
        base["end_sta"] = summary["max_end_sta"]
        base["start_sta_text"] = summary["min_start_sta_text"]
        base["end_sta_text"] = summary["max_end_sta_text"]
        base["remarks"] = summary["remarks"]
        consolidated.append(base)

    return consolidated
# === MULTI_ISLAND_SPEC_V1_END ===
# === PHASE3_MULTICORRIDOR_PATCHED ===
