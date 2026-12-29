# Engineering library

A tree of standard formulas and correlations (`backend/app/modules/engineering_library/entries/<branch>/<leaf>.toml`), found
by words and calculated for the values given. Tool: `jarvis_formulas`. In `jarvis_python`: `import engineering_library as lib`,
then `lib.calc(id, ...)`, `lib.find(words, known={...})`, `lib.source(id)` (the function itself, to adapt it).

## One source per formula

An entry is a short Python function (`fns/<module>.py`) and the fields beside it in the TOML file: outputs, inputs (symbols
from the single variable registry `entries/_variables.toml`: one unit and one definition per symbol), `requires` (impossible
inputs), `ranges` (outside: still calculated, with a warning), `basis`, accuracy, source (author, year, title, reference,
equation, `opened`), English and Italian search words, one pitfall, worked examples (`kind` exact, published or by-hand: the
expected value never comes from our own function) and recorded checks. The readable `equation` is a text field of the same
entry; a test parses it with sympy and compares it with the function, except where it is piecewise or implicit
(`equation_check = "reader"` with a note: checked by the reader only).

## Levels

- `draft`: found by the local model; kept in the local data folder only and offered as "already found, source X", never as a formula.
- `reviewed`: the equation was read from an opened source and the worked example is reproduced (recorded checks).
- `official`: read by two readers in all (the author's own reading is the first, a fresh context is the second) and compared
  numerically with an independent rewrite by someone else than the author
  (`python -m app.modules.engineering_library.review compare <id> <rewrite.py> <function> --who <reader> [--tolerance 1e-6]`, 50+ points over
  the validity range; a looser tolerance, at most 1e-3, is for sources that print rounded constants and is recorded with the check).
  The checks of the second readers are in `entries/_checks/<id>.json`. An entry whose second reading found a difference, or only a weak
  or secondary source, stays `reviewed` and says so in its pitfalls.

`tests/test_engineering_library.py` refuses a level the recorded checks do not support. A problem reported on an entry
shows it as `draft` (from `official`: `reviewed`) until it is rechecked. Drafts, reported problems and the list of searches with no
answer (search words only) live under `<data_root>/engineering_library/`, never in the repository.

## Problem types

`[[problem]]` entries are optional help: 3-6 short steps, typical mistakes, orders of magnitude, a link to the existing
method sheet. The links to formulas are stored there only; the problems of a formula are computed by reverse lookup.
`suggest(text)` returns branch and problem names with how to open them, never a body.

## Coverage of Rohde, "Graphs, Formulas and Tables relevant to Transport Phenomena", 2nd ed. (TU Delft OPEN 2026, CC BY 4.0, doi:10.59490/mt.248)

Read from the rendered pages 4, 11 and 12; its sections are the checklist of transport branches.

| Section | State |
| --- | --- |
| Definitions: dimensionless numbers | Re, Pr, Gz, Dean covered; the rest missing |
| Important correlations: heat (tube) | laminar 3.66, turbulent 0.027 Re^0.8 Pr^(1/3) covered, with the entry-region and other tube correlations |
| Important correlations: species, combined, flow around bodies | missing (branch `mass-transfer` planned, empty) |
| Drag and friction: Fanning in tubes, laminar, Blasius, McAdams | covered (Darcy convention, 4f) |
| Drag and friction: local restrictions (bends, section changes, valves), pumps (NPSH, power, affinity), stirred vessels (power, Reynolds, suspension, shear, blend time) | covered, all `reviewed` |
| Drag coefficients, hydraulic diameters, conical contractions and diffusers, butterfly valves, laminar blend time | missing |
| Mechanics of materials: beams, sections, buckling, pressure vessels, shafts, von Mises, thermal stress | covered, all `reviewed` (derived here, no book page opened) |
| External convection (cylinder crossflow, flat plate, natural convection), radiation of a small body, cylinder-wall conduction, critical radius | covered, all `reviewed` |
| Microscopic and macroscopic balances; non-stationary transport; mathematics | missing |
| Properties of materials (water, air, other fluids) | missing (branch `properties` planned, empty) |

## Inserts and fins

Twisted tape (Manglik-Bergles: laminar friction and mean Nusselt, Hong-Bergles local Nusselt, turbulent friction and
Nusselt), wire coil (Garcia et al. 2005: friction and two Nusselt forms), laminar mixed convection in a smooth tube and
the thin-strip fin efficiency are in `entries/heat-transfer/`. Each tape entry states: velocity and Re of the EMPTY tube,
tube inside diameter, `y` = length of a 180-degree twist over the diameter, Fanning or Darcy (the laminar entry gives
Fanning, the turbulent one Darcy; both are returned), and `dP` when `rho`, `u` and `L` are given. For the transition region
(Re about 2000-10000) none of the sources read states a blend: both ends are shown, each flagged outside its range, and
the case lies between them. All insert entries are at level `reviewed` (one reader); the second, fresh reading was not done.
The original Manglik-Bergles, Hong-Bergles and Petukhov papers were not opened; the equations come from the open sources
named in each entry. The Re range of the Garcia Nusselt equations is not stated on the pages read.
