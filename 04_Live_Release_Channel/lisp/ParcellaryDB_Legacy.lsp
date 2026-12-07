;;; ============================================================================
;;; ParcellaryDB_Legacy.lsp - Vanilla AutoLISP Fallback (AutoCAD 2002+)
;;; Commands:
;;;   PLHATCH  - Hatch selected closed lot polylines and place rounded area text
;;;   PLAREA   - Label rounded area (A=XXX Sq.M.) inside selected closed polyline
;;; ============================================================================

(defun pl:get-bbox-center (ent / elist pts xs ys minx maxx miny maxy)
  (setq elist (entget ent) pts '())
  (foreach item elist
    (if (= (car item) 10)
      (setq pts (cons (cdr item) pts))
    )
  )
  (if pts
    (progn
      (setq xs (mapcar 'car pts)
            ys (mapcar 'cadr pts)
            minx (apply 'min xs) maxx (apply 'max xs)
            miny (apply 'min ys) maxy (apply 'max ys))
      (list (/ (+ minx maxx) 2.0) (/ (+ miny maxy) 2.0) 0.0)
    )
    nil
  )
)

(defun pl:place-area-label (ent txtH / areaVal areaStr ctr oldOsm)
  (setq oldOsm (getvar "OSMODE"))
  (setvar "OSMODE" 0)
  (command "_.AREA" "_O" ent)
  (setq areaVal (getvar "AREA"))
  (setq areaStr (strcat "A=" (rtos areaVal 2 0) " Sq.M."))
  (setq ctr (pl:get-bbox-center ent))
  (if ctr
    (command "_.-TEXT" "_J" "_MC" ctr txtH 0 areaStr)
  )
  (setvar "OSMODE" oldOsm)
  areaVal
)

(defun c:PLAREA (/ ss i ent txtH totalArea)
  (setq txtH (getreal "\nText height <2.5>: "))
  (if (not txtH) (setq txtH 2.5))
  (prompt "\nSelect closed lot polylines to label: ")
  (setq ss (ssget '((0 . "LWPOLYLINE,POLYLINE"))))
  (if ss
    (progn
      (setq i 0 totalArea 0.0)
      (while (< i (sslength ss))
        (setq ent (ssname ss i))
        (setq totalArea (+ totalArea (pl:place-area-label ent txtH)))
        (setq i (1+ i))
      )
      (princ (strcat "\n[ParcellaryDB Legacy] Labeled " (itoa (sslength ss))
                     " lot(s). Total Area = " (rtos totalArea 2 2) " Sq.M."))
    )
    (princ "\n[ParcellaryDB Legacy] No polylines selected.")
  )
  (princ)
)

(defun c:PLHATCH (/ ss i ent txtH pat scale oldOsm)
  (setq pat (getstring "\nHatch pattern <ANSI31>: "))
  (if (= pat "") (setq pat "ANSI31"))
  (setq scale (getreal "\nHatch scale <1.0>: "))
  (if (not scale) (setq scale 1.0))
  (setq txtH (getreal "\nLabel text height <2.5>: "))
  (if (not txtH) (setq txtH 2.5))
  (prompt "\nSelect closed lot polylines to hatch and label: ")
  (setq ss (ssget '((0 . "LWPOLYLINE,POLYLINE"))))
  (if ss
    (progn
      (setq oldOsm (getvar "OSMODE"))
      (setvar "OSMODE" 0)
      (setq i 0)
      (while (< i (sslength ss))
        (setq ent (ssname ss i))
        (command "_.-HATCH" "_P" pat scale 0 "_S" ent "" "")
        (pl:place-area-label ent txtH)
        (setq i (1+ i))
      )
      (setvar "OSMODE" oldOsm)
      (princ (strcat "\n[ParcellaryDB Legacy] Hatched and labeled " (itoa (sslength ss)) " lot(s)."))
    )
    (princ "\n[ParcellaryDB Legacy] No polylines selected.")
  )
  (princ)
)

(princ "\n[ParcellaryDB Legacy] Loaded (AutoCAD 2002+ fallback). Commands: PLHATCH, PLAREA\n")
(princ)