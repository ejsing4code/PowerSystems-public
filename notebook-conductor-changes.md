# Changes to the PowerFactory notebook and CONDUCTOR

The integration lets CONDUCTOR reproduce the notebook’s nominal load flow and use the same solver for line and generator outages. The handoff is a native pandapower JSON export.

## PowerFactory conversion notebook

The master notebook builds on the original conversion workflow in three places. [Notebook](powerfactory-to-pandapower/PFD_to_Pandapower.ipynb)

| Notebook step | Change |
| --- | --- |
| **Cell 11a — Capture limits and solve** | Capture the active PowerFactory study case, scenario, solver options, local external-grid voltage target, and configured reactive-power bounds. Solve the model after reloading it from JSON to verify that the export contains the data needed for a standalone run. |
| **Cell 12 — Export JSON and Excel** | Write the reusable model and solver metadata to JSON, preserving the original setpoints. Write the solved copy to Excel for inspection. |
| **Cells 13a and 14 — Compare results** | Compare the corrected solve with PowerFactory and the earlier pandapower trial. Use the external-grid bus as the common angle reference and report missing or unmatched results. |

For the CONDUCTOR integration, we moved the existing solver into [`load_flow_solver.py`](powerfactory-to-pandapower/scripts/load_flow_solver.py) and updated the notebook and exporter to import it. [`load_flow_limits.py`](powerfactory-to-pandapower/scripts/load_flow_limits.py) handles PowerFactory data capture. The shared solver runs on a copy of the JSON model without a live PowerFactory session. If the external grid reaches a fixed reactive-power bound, the solver finds the voltage that holds it at that bound. The input model retains the nominal voltage target for future runs. Generator source metadata records parallel-unit counts and now also captures the motor flag where PowerFactory provides it. [Operating-point capture](powerfactory-to-pandapower/scripts/operating_point.py)

## CONDUCTOR

| Area | Change |
| --- | --- |
| **Upload and restore** | Automatically select `powerfactory_limit_aware` when the export contains valid slack limits and captured solver options. Preserve the imported voltage-controlled generators and starting transformer taps. Ordinary uploads continue to use pandapower’s standard solver. |
| **Nominal results** | Use the shared solver for the nominal security assessment and the network snapshot that feeds the load and generation charts. Report the selected solver in the response. |
| **N‑1 studies** | Use the shared solver for individual outages and the full nominal sweep. Test in-service lines and eligible source generators, including units imported as `sgen`. Keep the external-grid connection in service and check transformer loading after each outage. |
| **Outage reporting** | Start each outage from the same nominal inputs. Report voltage and loading violations, failed solves, and disconnected load. Flag unmatched generators and rows that represent multiple physical units when a single-unit outage cannot be represented. |
| **LLM tools** | Describe the nominal line-and-generator scope to the agent. Expose eligible generator table and row indices in the nominal snapshot so the agent can select a specific unit. Report incomplete sweep coverage explicitly. |

[Solver selection and generator matching](CONDUCTOR/backend/powerfactory_load_flow.py) · [Backend integration](CONDUCTOR/backend/main_backend.py) · [Contingency engine](CONDUCTOR/backend/ca_engine.py)

## Verification

- **Conversion and integration checks.** All 35 conversion tests passed. Focused CONDUCTOR tests checked solver selection, restore, agreement between single outages and the sweep, islanding, failed solves, and sweep-order independence.
- **Saved-export sweep.** All 72 outages converged across 46 lines and 26 generators. One line outage caused a voltage violation. No outage disconnected load.
- **Live PowerFactory comparison.** Both tools gave **0.944054 p.u.** at the Pärnu industrial bus after opening Saare–Pärnu cable(1), below the **0.950 p.u.** limit. The live comparison covered the nominal base case and this cable outage. Other live line and generator outage checks remain pending. [Validation details](powerfactory-to-pandapower/README.md#matched-nominal-and-saarepärnu-outage-comparison)
