# 450 — One card stoichiometry for the steady unit and the dynamic engine

Status: in_review
Depends on: 449

## Goal

The per-biomass coefficients of the culture equations (nitrogen taken up, oxygen released, carbon taken up,
alkalinity change) come from one place: the pinned model card's elemental formula and nitrogen source. The steady
loop-reactor unit and the dynamic engine both apply that one vector, so their balances cannot drift apart, and the
alkalinity of the dynamic carbon state follows the card's nitrogen source instead of a fixed sign.

## Why

- `dynamic_engine.py` (carbon state, `carbon_mode == "state"`) adds `+(nitrogen_quota / 0.0140067) * rx` to
  alkalinity for every card. That is the nitrate convention: assimilating nitrate raises total alkalinity by 1 mol per
  mol N, assimilating ammonium lowers it by 1 mol per mol N, and assimilating phosphate raises it by 1 mol per mol P
  (Wolf-Gladrow et al. 2007, Mar. Chem. 106, 287–300, explicit conservative expression of total alkalinity). The
  default card nitrogen source is `NH3` (`bio_models/service.py`), so the default dynamic pH moves the wrong way as
  the culture grows, and the phosphate term is missing for every card.
- The carbon uptake uses the scenario's `biomass_carbon_fraction` (stored default 0.50) without telling the engineer
  what the pinned card's formula implies. The two can differ by several percent, and the carbon balance is then not
  closed against the same biomass the nitrogen and oxygen terms use.
- `pbr_unit._full_rhs` and the dynamic-engine rhs each write `X: +1, N: −q, O₂: +Y_O₂` by hand.

## Code facts checked at `2cbc34cf`

- `bio_models/service.py::resolve_growth_model` calls `forms.stoich_photoautotrophic(a, b, c, d, w_ash, n_source)`
  and returns `nitrogen_quota` and `oxygen_yield` (kg per kg total dry biomass) plus the full `stoichiometry` dict;
  `card["n_source"]` is `NH3` or `HNO3`.
- `forms.stoich_photoautotrophic` balances `CH_aO_bN_cP_d` per C-mol; `total_g = biomass_g / (1 − w_ash)` is the
  mass of total dry biomass per C-mol. So the card's carbon fraction is `12.011 / total_g`, mol N per kg is
  `c / total_g`·1000, mol P per kg is `d / total_g`·1000.
- `pbr_unit.build_growth` builds the `Growth` dataclass from that model dict; `dynamic_engine._growth_for_unit`
  calls `build_growth` for every unit, so `Growth` is the object both paths share.
- `pbr_unit._full_rhs` (steady unit): `r_x = (μ − loss)·X`; `dN = −q·r_x + D(N_in − N)`;
  `dO₂ = Y·r_x − kLa(O₂ − O_sat) + D(O_in − O₂)`.
- `dynamic_engine.py` rhs (~line 1870): same X/N/O₂ terms with transfer written `kLa(O_sat − O₂)` and added; this is
  the same physics with the opposite sign of the reported transfer quantity, not a defect. Carbon terms (~1890):
  `rx_dic = −(f_c / 0.012011)·rx`, `rx_alk = +(q / 0.0140067)·rx`, `f_c` from the scenario.
- `dynamic_models.py`: `biomass_carbon_fraction: float = Field(default=0.50, gt=0, le=1)`; the Scenario editor shows
  and stores it (`ScenarioEditor.tsx`, default 0.5 in `dynamicLogic.ts`), so stored scenarios carry an explicit value.

## Scope

In scope:
- A small kernel function (in `bio_models/`, next to `forms.stoich_photoautotrophic`, which it reuses) that turns a
  resolved model (formula coefficients, `w_ash`, `n_source`) into a per-kg-biomass vector:
  `nitrogen_kg` (= today's `nitrogen_quota`), `oxygen_kg` (= today's `oxygen_yield`), `carbon_fraction`,
  `carbon_mol`, `alkalinity_mol` (= (±c + d)/total_g·1000, `+c` for `HNO3`, `−c` for `NH3`).
- `Growth` carries that vector (built in `build_growth`); `pbr_unit._full_rhs` and the dynamic-engine rhs apply it
  through one shared helper instead of writing the coefficients by hand.
- Dynamic carbon state: alkalinity uses `alkalinity_mol` from the card. Carbon uptake keeps using the scenario's
  `biomass_carbon_fraction` (it is the engineer's setting and is stored), and the run manifest records both the
  scenario value and the card-derived fraction, with a warning finding when they differ by more than 1 % relative.
- Replace the literal molar masses `0.012011` and `0.0140067` in the engine with the kernel's values (one table).

Out of scope (binding non-goals):
- No change to the stored scenario schema or the UI; making "use the card's carbon fraction" a selectable option is a
  later slice.
- No new state field, no change of the periodic solver, the state layout or the dynamic-engine stride (path card
  FW-06).
- No change to how `nitrogen_quota` and `oxygen_yield` are computed: steady-unit and dynamic X/N/O₂ results stay
  bitwise or within 1e-12 relative.
- No change of the oxygen-transfer reporting convention.

## Files likely touched

- `backend/app/modules/bio_models/forms.py` or a new `backend/app/modules/bio_models/stoichiometry.py`
- `backend/app/modules/process_stack/pbr_unit.py`
- `backend/app/modules/process_stack/dynamic_engine.py`
- `backend/app/modules/bio_models/module.toml` if a file is added
- tests: new `backend/tests/test_card_stoichiometry_450.py`; existing carbon-state tests only where the alkalinity
  physics changes their expectation

## Design constraints

- One source of per-biomass coefficients; no literal molar mass or yield left in the two rhs functions.
- An existing carbon test whose expected value changes because of the alkalinity sign or the phosphate term is
  updated with the new expectation derived by hand in the test (comment shows the arithmetic); no tolerance is
  widened and no test is skipped.

## Acceptance criteria

1. Element balance, property test: for random valid `(a, b, c, d, w_ash)` and both nitrogen sources, the kernel's
   vector together with the `stoich_photoautotrophic` coefficients closes C, H, O, N, P to 1e-12, and
   `carbon_fraction == 12.011 / total_g`.
2. Alkalinity: for a card with `c = 0.15, d = 0.01, w_ash = 0.1`, `alkalinity_mol` equals `(−0.15 + 0.01)/total_g·1000`
   for `NH3` and `(+0.15 + 0.01)/total_g·1000` for `HNO3`; a dynamic carbon-state run with an `NH3` card and growth
   shows alkalinity falling, with `HNO3` rising, each matching the integrated `alkalinity_mol · ∫rx dt` within 1e-6
   relative.
3. Steady-unit goldens (`test_pbr_unit_170*.py`, `test_physics_metamorphic_447.py`, `test_culture_loop_184*.py`) and
   dynamic-engine X/N/O₂ results unchanged (in carbon-state runs: when the CO₂
   half-saturation is 0, so pH does not feed back on growth).
4. A dynamic run with scenario `biomass_carbon_fraction` 0.50 and a card whose formula gives a different fraction
   records both values in the manifest and emits the warning finding; equal values emit none.
5. Grep test: no `0.012011`, `0.0140067`, `nitrogen_quota * rx` or `oxygen_yield * rx` in `dynamic_engine.py` or
   `pbr_unit.py` outside the shared helper.
6. `test_carbon_ph_state_322.py`, `test_sidestream_co2_card_444.py` and the dynamic-engine tests pass.
