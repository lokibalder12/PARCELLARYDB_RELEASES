# ParcellaryDB v32.1 User, Installation & Command Manual

## 1. Installation & Initialization (No `.bat` File Needed)

ParcellaryDB `v32.1` (`32.1.0-NET`) initializes directly through **`Run-ParcellaryDB.ps1`** in PowerShell—there is no `.bat` launcher in the package.

### Step-by-Step Setup
1. **Close Civil 3D / AutoCAD Completely:** Exit all Civil 3D and AutoCAD windows and verify in Task Manager that no `acad.exe` process is running.
2. **Extract the Release ZIP to `C:\ParcellaryDB_Add-in`:** Extract `ParcellaryDB_Add-in_v32.1.zip` directly into `C:\` so the folder path is `C:\ParcellaryDB_Add-in` (not nested as `C:\ParcellaryDB_Add-in\ParcellaryDB_Add-in`). Verify `Run-ParcellaryDB.ps1` and `parcellary_engine.py` sit directly inside `C:\ParcellaryDB_Add-in`.
   * *Why `C:\`?* Placing the add-in directly under `C:\` (beside standard desktop apps) helps avoid false-positive blocking by security or cleanup utilities such as Avast or CCleaner.
3. **Install/Upgrade Python Dependencies & Run the PowerShell Setup Script:** Open **PowerShell** inside `C:\ParcellaryDB_Add-in` (Shift + Right-Click in the folder → **Open PowerShell window here** or **Open in Terminal**) and run:
   ```powershell
   python -m pip install --upgrade shapely pandas openpyxl
   powershell -ExecutionPolicy Bypass -File .\Run-ParcellaryDB.ps1
   ```
   *(Running `pip install --upgrade shapely pandas openpyxl` first ensures all Python packages are ready and avoids Windows PowerShell 5.1 stderr interruptions.)*
   The script automatically unblocks extracted files, verifies Python 3 (`shapely`, `pandas`, `openpyxl`) and the .NET 8 SDK, compiles `ParcellaryDB.Net.dll` for your installed Civil 3D / AutoCAD version (`net48`, `net8`, or `net10`), installs the autoload bundle to `%APPDATA%\Autodesk\ApplicationPlugins\ParcellaryDB.bundle`, writes `ParcellaryDB_Autoload.lsp`, and syncs the compiled DLL + engine to `03_Live_Release_Channel` so teammates can update via `PLUPDATE`.
   * *Verification:* Confirm the console prints `[OK] Built net8\ParcellaryDB.Net.dll` (or your matching target slot) and ends with `=== Setup Complete (v32.1) ===`.
4. **Launch Civil 3D & Trust the Add-In:** Open Civil 3D. If the **Security - Unsigned Executable File** dialog appears for `ParcellaryDB.Net.dll`, click **Always Load**.
   * *Verification:* Confirm the **ParcellaryDB** menu appears on the top menu bar (`MENUBAR = 1`), then run `PLHELP` (or `PLMENU`) and `PLCHECKUPDATE` at the command line—`PLCHECKUPDATE` should report `Up to date with 32.1.0-NET`.
   * *Manual Fallback (if commands do not load automatically):* Run `NETLOAD` and select `C:\ParcellaryDB_Add-in\ParcellaryDB.Net.dll`, or add `C:\ParcellaryDB_Add-in\ParcellaryDB_Autoload.lsp` via `APPLOAD` → **Startup Suite**.

---

## 2. Commands & Command Shortcuts

| Command | Alias / Shortcut | Purpose |
| :--- | :--- | :--- |
| `PARCELLARYDB` | — | Runs corridor clip against `_LotParcelDB.txt` using selected `C-ROAD-ASSM` polylines (auto-stitching 2 open parallel ROW curves or closed loops), writes `_ParcellaryDB.txt`, `<Project>_ParcellaryRoad.json`, CSV reports, and `_QC_Remarks.xlsx`, runs diagnostics, and auto-plots `AffectedLot-Clip` boundaries, `ANSI31` hatches, and `A=... Sq.M.` labels at exact 1:1 coordinates. |
| `PLHATCH` | — | Plots associative `ANSI31` hatches on `C-PROP-PATT` (perpendicular to road, RGB `147,149,152`, scale `0.5`, transparency `0`) bound to exact clipped polylines on `AffectedLot-Clip`. |
| `PLAREA` | — | Plots `A=<value> Sq.M.` labels on `C-PROP-TEXT` (Yellow) parallel to road angle across all or selected `LotNumber` labels (3-tier prefix & `(X, Y)` spatial lookup). |
| `PLLEADER` | — | Modular Move-style Area MLeader (`AreaLeaderCommands.cs`): select `A=... Sq.M.` text (or pre-select), pick base point inside hatch (`Enter` = original position), pick destination; creates a Green (`PARCELLARY-LEADER`, `ByLayer`) Straight Right-Angle (`_Open90`, size `0.50`) `MLeader` with no landing, max 3 points, 90° elbow, invisible background mask, Yellow text color, and `[Settings]` for Head Size & Tail Length. |
| `PLTABLE` | — | Opens the **Parcellary Data Table** configuration dialog, prompts `Rows per table <default>:` when Split is enabled, draws the table grid with magenta row highlighting (`ACI 6`) for QC remarks, and highlights remark lots on `PARCELLARY-OVERLAP`. |
| `PLPLATE` | — | Generates multi-sheet plate layouts (`ParcellaryPlate_...`) with `Rows per plate <default>:` prompt. |
| `PLEXPORTCSV` | — | Exports affected and unaffected lot schedules to CSV (`_ParcellaryTable.csv`, `_UnaffectedLots.csv`), `_QC_Remarks.xlsx`, and `_ParcellaryRoad.json`. |
| `PLDISPROAD` | — | Reads `<Project>_ParcellaryRoad.json` (next to `_ParcellaryDB.txt` or via picker) and plots the saved `C-ROAD-ASSM` corridor polylines in Blue (`ACI 5`) at exact 1:1 coordinates across PCs/DWGs. |
| `PLDISPLAYAFFECTEDLOTNUMBER` | `PLDISPLAYAFFECTED`, `PLDISPAFF` | Plots **only affected LotNumber text labels** directly on layer `LotNumber` (GEOMATHIKS-compatible) at true 1:1 centroids so they can be selected by `PLPLOTAFF`. |
| `PLPLOTLOTPARCELAFFECTED` | `PLPLOTAFF` | Selects `LotNumber` text on layer `LotNumber` (or `All`), resolves `"Lot "` / custom prefixes via 3-tier lookup against `_ParcellaryDB.txt`, and plots full affected lot boundaries on `AffectedLot` plus exact `AffectedLot-Clip` boundaries, `ANSI31` hatches, and `A=... Sq.M.` labels. |
| `PLSYNC` | — | Reconciles `_ParcellaryDB.txt` against updated `_LotParcelDB.txt` and `C-ROAD-ASSM` geometry (or auto-loads `_ParcellaryRoad.json`), prompts `Yes/No` before recomputing, offers optional stale entity cleanup, keeps `SyncStatus` strictly separate from `Remarks`, and refreshes drawing entities. |
| `PLSTA` | — | Plots alignment station ticks and chainage labels on `PARCELLARY-STA` (`20.0` m interval, `0.0` m start default). |
| `PLSTATBL` | — | Inserts the Station Chainage Table from cached `PLSTA` data. |
| `PLTIETBL` | — | Inserts the Tie Points Used Table extracted from `_LotParcelDB.txt` or `_ParcellaryDB.txt`. |
| `PLGCPTBL` | — | Inserts the Ground Control Points Established Table from imported GCP data. |
| `IMPORTGCP` | `PLIMPORTGCP` | Imports Ground Control Points (`.json`, Northing/Easting order). |
| `PLEXPORTSTA` | — | Exports Stationing + Northing, Easting data to `Parcellary_Stationing.csv`. |
| `PLRESCALE` | — | Updates annotation sizes (hatch scale, area label height, `PARCELLARY-LEADER` arrow/text sizes) in place without shifting world coordinates. |
| `PLCLEAR` | — | Clears in-memory cached lot rows and temporary `ParcellaryDB_IPC` files. |
| `PLMENU` | — | Opens the ParcellaryDB Workflow Hub dialog. |
| `PLCONFIG` | — | Configures paths, scales, minimum affected area (`0.10` sq.m.), split rows, `ANSI31` hatch scale (`0.50`), associative hatch toggle, label height, and leader Head Size (`0.50`) / Tail Length (`1.50`). |
| `PLHELP` | — | Prints a quick command summary to the Civil 3D command line. |
| `PLCHECKUPDATE` | — | Checks `03_Live_Release_Channel` or configured manifest URL for version/SHA-256 updates. |
| `PLUPDATE` | — | Performs manifest handshake, verifies SHA-256 checksum, stages payload, and swaps `parcellary_engine.py` + `ParcellaryDB.Net.dll` across all bundle slots (`Contents`, `net48`, `net8`, `net10`) via `Apply-Handshake.ps1` once Civil 3D closes. |

---

## 3. Layer Dictionary (Definition of Layers)

| Layer Name | Default Color | Entity Type | Created / Used By | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `C-ROAD-ASSM` | Blue (`ACI 5`) | Polyline | `PARCELLARYDB`, `PLSYNC`, `PLDISPROAD` | Required road right-of-way (ROW) corridor boundary layer. Commands validate selection and prompt if curves are not on `C-ROAD-ASSM`. |
| `LotNumber` | Default / White | `DBText` | `PLDISPAFF`, `PLPLOTAFF`, `PLAREA`, `PLTABLE` | GEOMATHIKS-compatible lot number labels used for lot selection and 3-tier lookup. |
| `AffectedLot` | Default / White | Polyline | `PLPLOTAFF` | Full parcel boundary of selected affected lots. |
| `AffectedLot-Clip` | Yellow (`ACI 2`) | Polyline | `PARCELLARYDB`, `PLHATCH`, `PLPLOTAFF`, `PLSYNC` | Exact clipped affected-portion boundary polyline matching each hatch 1:1 (linked when Associative Hatch is enabled). |
| `C-PROP-PATT` | TrueColor `147,149,152` | `Hatch` | `PARCELLARYDB`, `PLHATCH`, `PLPLOTAFF`, `PLSYNC` | Affected portion hatch (`ANSI31`, perpendicular to road, scale `0.50`, transparency `0`, associative by default). |
| `C-PROP-TEXT` | Yellow (`ACI 2`) | `DBText` | `PARCELLARYDB`, `PLAREA`, `PLPLOTAFF`, `PLSYNC` | Affected area callouts (`A=10 Sq.M.`) parallel to `C-ROAD-ASSM`. |
| `PARCELLARY-LEADER` | Green (`ACI 3`) | `MLeader` | `PLLEADER`, `PLRESCALE` | Straight Green Right-Angle (`_Open90`, size `0.50`, no landing, max 3 points) area callouts with Yellow text. |
| `PARCELLARY-OVERLAP` | Magenta (`ACI 6`) | Polyline | `PLTABLE` | Model-space highlight outlines for lots flagged with QC remarks. |
| `PARCELLARY-STA` | Default / White | `Line`, `DBText` | `PLSTA` | Alignment stationing ticks and chainage labels. |
| `TEXT` | Default (Magenta `ACI 6` for remark rows) | `Polyline`, `Line`, `DBText` | `PLTABLE`, `PLPLATE`, `PLSTATBL`, `PLTIETBL`, `PLGCPTBL` | Parcellary schedules, stationing, tie point, and GCP tables. |
| `PLATE-FRAME` | Default / White | Polyline | `PLPLATE` | Layout plate border frames. |

---

## 4. Definition of Terms & Data Files

* **`_LotParcelDB.txt`:** Master parcel database containing full parcel geometry rings, tie points, survey/block/lot numbers, claimant/owner details, and location fields.
* **`_ParcellaryDB.txt`:** Portable pipe-delimited (`|`) corridor-clipped working database storing affected lots, exact & rounded areas, QC `Remarks`, `SyncStatus`, and affected coordinates (`Coordinates`, `AffLoopsJson`, `IslandLabelsJson`).
* **`_ParcellaryRoad.json` (Option A Companion Sidecar):** Saved automatically beside `_ParcellaryDB.txt` to store exact `C-ROAD-ASSM` corridor geometry for multi-PC and multi-DWG workflows (`PLDISPROAD` and `PLSYNC`) while keeping `_ParcellaryDB.txt` 100% clean for Excel.
* **`_QC_Remarks.xlsx`:** Multi-sheet Excel audit workbook (`Remarks_Lots`, `Phantom_Affected`, `Overlapping_Lots`) flagging phantom remaining areas (`TotRound - AffRound != round_half_up(RemainingArea)`), multi-island splits, whole-lot snaps, and overlaps.
* **`Remarks` vs. `SyncStatus`:** `SyncStatus` tracks synchronization state (`SYNCED`, `SYNCED_FROM_LOTDB`, `LOT_REPOSITIONED`, `ROAD_SHIFTED`, `NEWLY_AFFECTED`, `NO_LONGER_AFFECTED`). `Remarks` strictly records deduplicated QC issues only (blank when clean).
* **Live Release Channel (`03_Live_Release_Channel`):** Single source of truth for `PLCHECKUPDATE` and `PLUPDATE`. Keep `parcellary_engine.py`, `update_manifest.json`, and `ParcellaryDB.Net.dll` with their exact filenames; check `CURRENT_VERSION_v32.1-NET.txt` to visually identify the active release version.

---

## 5. Updating Across PCs (`Run-ParcellaryDB.ps1` vs. `PLUPDATE`)

* **When C# code (`.cs`) changes (new commands, UI, or AutoCAD API fixes):** On one build PC with Civil 3D, extract the new release ZIP to `C:\ParcellaryDB_Add-in` and run `Run-ParcellaryDB.ps1`. It compiles `ParcellaryDB.Net.dll` locally AND automatically publishes the compiled `ParcellaryDB.Net.dll`, `parcellary_engine.py`, and `update_manifest.json` to `03_Live_Release_Channel`.
* **On all other PCs (or for Python-only updates):** Run `PLUPDATE` inside Civil 3D, then close Civil 3D so `Apply-Handshake.ps1` swaps `parcellary_engine.py` and `ParcellaryDB.Net.dll` across all bundle slots automatically.
