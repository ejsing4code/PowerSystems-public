# CONDUCTOR code changes

This rundown compares the local `CONDUCTOR` working tree with its pinned revision, `427c0b0a889cdd01647cb687f8a7fd48f21d0653`. There are **two new Python files and six modified Python files**. The submodule pin is still at that revision. The full diff at the end includes the complete source of both new files.

## File inventory

| Status | File | Purpose |
| --- | --- | --- |
| **New** | [`backend/powerfactory_load_flow.py`](CONDUCTOR/backend/powerfactory_load_flow.py) | Select the solver, load the shared implementation, and map PowerFactory generators to outage candidates. |
| **New** | [`tests/test_powerfactory_nominal.py`](CONDUCTOR/tests/test_powerfactory_nominal.py) | Exercise nominal and N‑1 behavior through the backend API. |
| **Modified** | [`backend/main_backend.py`](CONDUCTOR/backend/main_backend.py) | Integrate the solver into upload, restore, nominal reports, and outage endpoints. |
| **Modified** | [`backend/rsa_engine.py`](CONDUCTOR/backend/rsa_engine.py) | Accept a solver that returns a solved network for the security assessment. |
| **Modified** | [`backend/ca_engine.py`](CONDUCTOR/backend/ca_engine.py) | Accept the same solver interface for post-outage assessments. |
| **Modified** | [`llm_agent/agent/system_prompt.py`](CONDUCTOR/llm_agent/agent/system_prompt.py) | Tell the agent how to select a generator and report incomplete coverage. |
| **Modified** | [`llm_agent/agent/tool_schemas.py`](CONDUCTOR/llm_agent/agent/tool_schemas.py) | Update the tool descriptions for single outages and sweeps. |
| **Modified** | [`llm_agent/agent/tools.py`](CONDUCTOR/llm_agent/agent/tools.py) | Update the single-outage wrapper’s documentation. |

## New files

### `backend/powerfactory_load_flow.py`

- Defines the solver identifiers `pandapower` and `powerfactory_limit_aware`. `solver_name(net)` selects the standard solver when `powerfactory_slack_limits` is absent. If the key is present, it checks that the export includes a source identifier, integer grid and bus indices, a finite positive nominal voltage, and boolean options for control, P limits, and Q limits. When Q limits are enabled, it also checks that the two bounds are finite and ordered. Invalid metadata raises `ValueError`.
- `_shared_solver()` adds the sibling `powerfactory-to-pandapower/scripts` directory to the import path when it exists and caches the import of `solve_with_limits`. `solve_limit_aware(net)` calls that implementation and returns its solved copy. The numerical method lives in [`load_flow_solver.py`](powerfactory-to-pandapower/scripts/load_flow_solver.py), outside the CONDUCTOR submodule.
- `generator_outages(net)` reads the saved PowerFactory generator records and maps the source object name to one row in `net.gen` or `net.sgen`. It considers `ElmSym`, `ElmGenstat`, and `ElmPvsys`, skips inactive sources and sources marked as motors, and returns a dictionary keyed by `(table, index)`. Missing or incomplete metadata, ambiguous matches, and known aggregates are returned as pending cases. A source with no parallel-unit count is accepted when the name matches a single row.

### `tests/test_powerfactory_nominal.py`

- Adds a FastAPI `TestClient` fixture using temporary storage for upload files and restore records.
- `test_incomplete_slack_metadata_is_rejected_without_replacing_network()` checks standard solver selection, the line-and-transformer sweep for an ordinary network, and HTTP 400 for malformed slack metadata. It checks that the active network and its saved upload record survive the rejected upload.
- `test_nominal_solver_matches_export_before_and_after_restore()` checks that the imported generator modes and current taps are retained. It compares solver output for upload, nominal assessment, nominal snapshot, restore, and a second assessment after restart. The assertions cover electrical result tables, taps, slack diagnostics, and the snapshot’s reported active and reactive import.
- `test_nominal_line_and_generator_outages()` uses a synthetic network to test an eligible `gen` and `sgen`, exclusion of a negative load and transformer from the outage list, a binding slack Q limit, and 4 MW of disconnected load. It compares single-outage and sweep results, reverses sweep order, forces a solver failure during an islanding outage, and verifies that a generator aggregate makes coverage incomplete.

## Modified files

### `backend/main_backend.py`

| Code | Specific change |
| --- | --- |
| Imports and `ContingencyRequest` | Imports the new adapter as `pf_flow`. Documents that `element_index` is a row label in the selected table, with `line`, `gen`, and `sgen` supported for eligible nominal studies. |
| `upload_network()` | Classifies the parsed network before persisting it. For a limit-aware export, sets `tap_policy_norm = "current"`, sets `convert_gen_to_sgen = False`, and calls the shared solver on a copy. Invalid metadata returns HTTP 400 and a failed limit-aware solve returns HTTP 422. Records the solver in the grid profile and upload response. |
| `_lifespan_from_uploaded()` | Reclassifies the saved network at startup. Validates tagged models with their shared solver, keeps the source generator modes and taps, and skips writing the first synthetic measurement tick over the loaded baseline. An invalid or unsolvable tagged upload returns control to the existing startup fallback. |
| `get_grid_constants_endpoint()` | Adds `load_flow_solver` to the active grid metadata exposed to the client. |
| `network_snapshot()` | For an eligible nominal request, replaces the input copy with the shared solver’s returned network. The chart and summary paths now read the updated slack exchange and losses. Adds `load_flow_solver` to the response and `element_type`, `element_index`, and `n1_eligible` to generator rows in tagged nominal snapshots. |
| `_run_rsa_snapshot()` | Supplies `solve=pf_flow.solve_limit_aware` to the RSA engine for an eligible nominal request. Returns HTTP 503 for a limit-aware solver error and includes the selected solver in successful responses. |
| `_powerfactory_outage_candidates()` | Adds a helper that combines line rows and matched generator rows, then filters out equipment and bus endpoints marked out of service. |
| `simulate_contingency()` | Validates nominal PowerFactory outages against that candidate list and sets `net_copy[kind].at[index, "in_service"] = False`. Runs the topology check before the solve, then uses the returned solved network for convergence and violations. Reports the outage name, solver, and slack diagnostics for tagged studies. A failed limit-aware solve can still report disconnected load, with `converged: false`, `total_violations: null`, and an error when available. |
| `_n1_sweep()` | Uses line and generator candidates for tagged nominal studies and line and transformer candidates for standard studies. Changes one service flag per trial and restores it in `finally`. The shared solver makes its own copy, so tap and controller changes stay local to each tagged solve. Records per-outage convergence, disconnected load, violation count, and slack diagnostics or error. Adds `untested_generator_outages` and `coverage_complete`. |
| `simulate_all_contingencies()` | Exposes the extra sweep fields in the API response. Declares the sweep secure only with complete coverage and zero violations, failed solves, or load disconnections. |

### `backend/rsa_engine.py` and `backend/ca_engine.py`

- Both functions gained a keyword-only `solve=None` parameter. When supplied, the engine uses `net = solve(net)` so the existing voltage and thermal checks read the returned results. The default still calls `pp.runpp(net)`.
- The RSA engine applies this in `real_time_security_assessment()`. The contingency engine applies it in `contingency_assessment_single()`, using the returned network’s `converged` flag. Its existing checks still evaluate transformer loading when the element removed is a generator or line.

### `llm_agent/agent/system_prompt.py`

- Adds instructions to look up an eligible generator’s table and row index through a nominal `get_current_conditions` call before requesting a generator outage.
- Adds instructions to report `untested_generator_outages` when `coverage_complete` is false and withhold a claim of N‑1 security while coverage is incomplete.

### `llm_agent/agent/tool_schemas.py`

- Updates the `simulate_contingency` description and the descriptions of `element_type` and `element_index`. It documents which element types apply and where the agent should obtain their indices. The request still uses the existing type and index parameters.
- Updates the `simulate_all_contingencies` description to explain the nominal PowerFactory sweep and its coverage reporting.

### `llm_agent/agent/tools.py`

- Changes only the `simulate_contingency()` docstring. It replaces hard-coded index ranges with the row index in the selected table and lists the generator kinds. The wrapper still sends the same request body to `/api/contingency/simulate`.

## Verification

The focused CONDUCTOR tests passed. The saved Estonia export converged for all 72 outages and reported one undervoltage at the default study limits. A live PowerFactory comparison confirmed the critical Saare–Pärnu outage, and live generator-outage validation remains pending. [Validation notes](powerfactory-to-pandapower/README.md)

## Exact code diff

Paths in the diff are relative to the `CONDUCTOR` directory. New files are shown as additions from `/dev/null`.

<details>
<summary>New backend/powerfactory_load_flow.py</summary>

```diff
diff --git a/backend/powerfactory_load_flow.py b/backend/powerfactory_load_flow.py
new file mode 100644
index 0000000..f35b2c0
--- /dev/null
+++ b/backend/powerfactory_load_flow.py
@@ -0,0 +1,103 @@
+"""Select and load the shared solver for limit-aware PowerFactory exports."""
+
+import sys
+from collections import defaultdict
+from functools import cache
+from math import isfinite
+from numbers import Integral, Real
+from pathlib import Path
+
+
+LIMIT_AWARE_SOLVER = "powerfactory_limit_aware"
+STANDARD_SOLVER = "pandapower"
+
+
+def solver_name(net) -> str:
+    """Ordinary exports can contain operating-point data without a slack model."""
+    if "powerfactory_slack_limits" not in net:
+        return STANDARD_SOLVER
+
+    limits = net["powerfactory_slack_limits"]
+    context = net.get("powerfactory_operating_point")
+    options = context.get("pandapower_options") if isinstance(context, dict) else None
+    if not isinstance(limits, dict) or not isinstance(options, dict):
+        raise ValueError("Expected powerfactory_slack_limits and powerfactory_operating_point.pandapower_options.")
+    for key in ("enforce_q_lims", "enforce_p_lims", "run_control"):
+        if type(options.get(key)) is not bool:
+            raise ValueError(f"Expected a boolean pandapower option {key!r} in the PowerFactory export.")
+    if not isinstance(limits.get("source"), str) or not limits["source"].strip():
+        raise ValueError("Expected a source identifier in the PowerFactory slack-limit metadata.")
+    for key in ("ext_grid_index", "bus_index"):
+        value = limits.get(key)
+        if isinstance(value, bool) or not isinstance(value, Integral):
+            raise ValueError(f"Expected an integer {key!r} in the PowerFactory slack-limit metadata.")
+    voltage = limits.get("vm_set_pu")
+    if not _finite_number(voltage) or voltage <= 0:
+        raise ValueError("Expected a positive nominal voltage in the PowerFactory slack-limit metadata.")
+    if options["enforce_q_lims"]:
+        low, high = limits.get("min_q_mvar"), limits.get("max_q_mvar")
+        if not (_finite_number(low) and _finite_number(high) and low <= high):
+            raise ValueError("Expected finite, ordered PowerFactory slack reactive-power limits.")
+    return LIMIT_AWARE_SOLVER
+
+
+def _finite_number(value) -> bool:
+    try:
+        return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)
+    except OverflowError:
+        return False
+
+
+@cache
+def _shared_solver():
+    scripts = Path(__file__).resolve().parents[2] / "powerfactory-to-pandapower" / "scripts"
+    if scripts.is_dir() and str(scripts) not in sys.path:
+        sys.path.append(str(scripts))
+    try:
+        from load_flow_solver import solve_with_limits
+    except ImportError as exc:
+        raise RuntimeError("The shared PowerFactory load-flow solver is unavailable in this CONDUCTOR installation.") from exc
+    return solve_with_limits
+
+
+def solve_limit_aware(net):
+    """Return a solved copy without changing the imported starting point."""
+    return _shared_solver()(net)
+
+
+def generator_outages(net) -> tuple[dict, list]:
+    """Match PowerFactory generating assets to rows in older notebook exports."""
+    sources = net.powerfactory_operating_point.get("generators")
+    if not isinstance(sources, list):
+        return {}, [{"reason": "Export is missing PowerFactory generator source metadata."}]
+
+    rows_by_name = defaultdict(list)
+    for table in ("gen", "sgen"):
+        for idx, name in net[table]["name"].items():
+            if isinstance(name, str):
+                rows_by_name[name].append((table, int(idx)))
+
+    sources_by_name = defaultdict(list)
+    pending = []
+    for source in sources:
+        if not isinstance(source, dict) or not isinstance(source.get("source"), str) or "active" not in source:
+            pending.append({"reason": "Export contains incomplete PowerFactory generator source metadata."})
+            continue
+        path = source["source"]
+        name, _, source_type = path.replace("\\", "/").rsplit("/", 1)[-1].rpartition(".")
+        if source_type in ("ElmSym", "ElmGenstat", "ElmPvsys"):
+            sources_by_name[name].append(source)
+
+    assets = {}
+    for name, sources in sources_by_name.items():
+        active = [source for source in sources if source["active"] and not source.get("is_motor")]
+        if not active:
+            continue
+        rows = rows_by_name[name]
+        if len(sources) != 1 or len(rows) != 1:
+            pending.append({"name": name, "reason": "Generator could not be matched to one exported row."})
+        elif active[0].get("parallel_units") not in (None, 1):
+            pending.append({"name": name, "reason": "Exported row represents multiple physical units."})
+        else:
+            assets[rows[0]] = name
+    return assets, pending
```

</details>

<details>
<summary>New tests/test_powerfactory_nominal.py</summary>

```diff
diff --git a/tests/test_powerfactory_nominal.py b/tests/test_powerfactory_nominal.py
new file mode 100644
index 0000000..d434707
--- /dev/null
+++ b/tests/test_powerfactory_nominal.py
@@ -0,0 +1,217 @@
+"""Exercise solver selection through upload, nominal assessment, and restore."""
+
+import io
+import os
+from pathlib import Path
+import tempfile
+import unittest
+from unittest.mock import patch
+
+from fastapi.testclient import TestClient
+from pandas.testing import assert_frame_equal
+import pandapower as pp
+import pandapower.networks as pn
+
+import main_backend as mb
+import powerfactory_load_flow as pf
+
+
+class PowerFactoryNominalTests(unittest.TestCase):
+    def setUp(self):
+        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
+        systems, data = scratch / "systems", scratch / "data"
+        self.enterContext(patch.dict(os.environ, {"GRID_PROFILE": "pglib_case14"}))
+        self.enterContext(patch.multiple(
+            mb,
+            SYSTEMS_DIR=str(systems), DATA_FILES_DIR=str(data),
+            _LAST_UPLOAD_SENTINEL=str(systems / "last_uploaded.json"),
+            _LAST_TIMESERIES_SENTINEL=str(data / "last_uploaded_timeseries.json"),
+            _LAST_FORECAST_SENTINEL=str(data / "last_uploaded_forecast.json"),
+            _PROPOSALS_FILE=str(systems / "proposals.json"),
+            _ASSUMPTIONS_FILE=str(systems / "assumptions.json"),
+            _SCENARIO_FILE=str(scratch / "scenario.json"),
+            app_data=mb.app_data.copy(), substations=list(mb.substations),
+            PG_MAX_DATA=mb.PG_MAX_DATA.copy(),
+        ))
+
+    @staticmethod
+    def upload(client, net, **form):
+        return client.post("/api/network/upload", data=form, files={
+            "file": ("grid.json", io.BytesIO(pp.to_json(net).encode()), "application/json"),
+        })
+
+    def test_incomplete_slack_metadata_is_rejected_without_replacing_network(self):
+        net = pn.case9()
+        net["powerfactory_operating_point"] = {"pandapower_options": {"run_control": False}}
+        with TestClient(mb.app) as client:
+            response = self.upload(client, net)
+            self.assertEqual(response.status_code, 200, response.text)
+            self.assertEqual(response.json()["load_flow_solver"], pf.STANDARD_SOLVER)
+            sweep = client.post("/api/contingency/simulate_all", json={"data_source": "nominal"})
+            self.assertEqual(sweep.status_code, 200, sweep.text)
+            self.assertEqual(sweep.json()["total_outages_tested"], len(net.line) + len(net.trafo))
+            previous = mb.app_data["net"]
+            stored = Path(mb._LAST_UPLOAD_SENTINEL).read_bytes()
+            net["powerfactory_slack_limits"] = {}
+            response = self.upload(client, net)
+            self.assertEqual(response.status_code, 400, response.text)
+            self.assertIn("enforce_q_lims", response.json()["detail"])
+            self.assertIs(mb.app_data["net"], previous)
+            self.assertEqual(Path(mb._LAST_UPLOAD_SENTINEL).read_bytes(), stored)
+
+    def test_nominal_solver_matches_export_before_and_after_restore(self):
+        net = pn.case14()
+        source = net.ext_grid.iloc[0]
+        net["powerfactory_slack_limits"] = {
+            "source": "External grid", "ext_grid_index": int(source.name),
+            "bus_index": int(source.bus), "vm_set_pu": float(source.vm_pu),
+            "min_q_mvar": -1000.0, "max_q_mvar": 1000.0,
+        }
+        net["powerfactory_operating_point"] = {"pandapower_options": {
+            "run_control": False, "enforce_q_lims": True, "enforce_p_lims": False, "numba": False,
+        }}
+        self.assert_export_matches(net)
+
+    def assert_export_matches(self, net):
+        scripts = Path(__file__).resolve().parents[2] / "powerfactory-to-pandapower" / "scripts"
+        if not (scripts / "load_flow_solver.py").is_file():
+            self.skipTest("The workspace's shared PowerFactory solver is required for this integration test.")
+        solve = pf.solve_limit_aware
+        expected = solve(net)
+        results = []
+
+        def capture(model):
+            solved = solve(model)
+            results.append(solved)
+            return solved
+
+        with patch.object(pf, "solve_limit_aware", capture):
+            with TestClient(mb.app) as client:
+                response = self.upload(client, net, tap_policy="neutral")
+                self.assertEqual(response.status_code, 200, response.text)
+                self.assertEqual(response.json()["load_flow_solver"], pf.LIMIT_AWARE_SOLVER)
+                self.assertEqual(response.json()["n_gens_remaining"], len(net.gen))
+                self.assertEqual(response.json()["tap_policy_applied"], "current")
+                self.assert_nominal_solver(client)
+                snapshot = client.post("/api/network/snapshot", json={"data_source": "nominal"})
+                self.assertEqual(snapshot.status_code, 200, snapshot.text)
+                report = snapshot.json()
+                self.assertEqual(report["load_flow_solver"], pf.LIMIT_AWARE_SOLVER)
+                self.assertTrue(report["power_flow_converged"])
+                self.assertAlmostEqual(report["ext_grid"]["P_import_mw"], expected.res_ext_grid.p_mw.sum(), places=4)
+                self.assertAlmostEqual(report["ext_grid"]["Q_mvar"], expected.res_ext_grid.q_mvar.sum(), places=4)
+            with TestClient(mb.app) as client:
+                self.assertEqual(mb.app_data["grid_profile"]["load_flow_solver"], pf.LIMIT_AWARE_SOLVER)
+                self.assert_nominal_solver(client)
+
+        self.assertEqual(len(results), 5)
+        for result in results:
+            for table in ("res_bus", "res_line", "res_trafo", "res_load", "res_gen", "res_sgen", "res_ext_grid", "trafo"):
+                assert_frame_equal(result[table], expected[table], check_exact=True)
+            self.assertEqual(result.powerfactory_slack_result, expected.powerfactory_slack_result)
+
+    def assert_nominal_solver(self, client):
+        response = client.post("/api/grid/rsa", json={"data_source": "nominal"})
+        self.assertEqual(response.status_code, 200, response.text)
+        self.assertEqual(response.json()["load_flow_solver"], pf.LIMIT_AWARE_SOLVER)
+
+    def test_nominal_line_and_generator_outages(self):
+        scripts = Path(__file__).resolve().parents[2] / "powerfactory-to-pandapower" / "scripts"
+        if not (scripts / "load_flow_solver.py").is_file():
+            self.skipTest("The workspace's shared PowerFactory solver is required for this integration test.")
+        net = pp.create_empty_network(sn_mva=100)
+        slack = pp.create_bus(net, 110, name="Grid bus")
+        generation = pp.create_bus(net, 110, name="Generation bus")
+        radial = pp.create_bus(net, 110, name="Radial load bus")
+        low_side = pp.create_bus(net, 20, name="Low-side bus")
+        pp.create_ext_grid(net, slack, name="External grid")
+        pp.create_line_from_parameters(net, slack, generation, 10, 0.1, 0.4, 0, 1, name="Main line")
+        radial_line = int(pp.create_line_from_parameters(net, slack, radial, 10, 0.1, 0.4, 0, 1, name="Radial line"))
+        pp.create_transformer_from_parameters(
+            net, generation, low_side, sn_mva=20, vn_hv_kv=110, vn_lv_kv=20,
+            vk_percent=10, vkr_percent=0.5, pfe_kw=0, i0_percent=0,
+        )
+        gen = int(pp.create_gen(net, generation, p_mw=10, vm_pu=1.01, min_q_mvar=-100, max_q_mvar=100, name="Plant"))
+        pp.create_sgen(net, slack, p_mw=1, name="Wind")
+        pp.create_sgen(net, slack, p_mw=1, name="Negative load")
+        pp.create_load(net, generation, p_mw=20, q_mvar=11, const_z_q_percent=100)
+        pp.create_load(net, radial, p_mw=4, q_mvar=0)
+        net["powerfactory_slack_limits"] = {
+            "source": "External grid", "ext_grid_index": 0, "bus_index": slack,
+            "vm_set_pu": 1.0, "min_q_mvar": -100.0, "max_q_mvar": 10.0,
+        }
+        net["powerfactory_operating_point"] = {
+            "pandapower_options": {"run_control": False, "enforce_q_lims": True, "enforce_p_lims": False, "numba": False},
+            "generators": [
+                {"source": "Grid\\Plant.ElmSym", "active": True, "parallel_units": 1},
+                {"source": "Grid\\Wind.ElmGenstat", "active": True, "parallel_units": 1},
+            ],
+        }
+
+        def find(results, kind, idx):
+            return next(row for row in results if (row["element_type"], row["element_index"]) == (kind, idx))
+
+        with TestClient(mb.app) as client:
+            uploaded = self.upload(client, net)
+            self.assertEqual(uploaded.status_code, 200, uploaded.text)
+
+            def post(path, **params):
+                response = client.post(f"/api/contingency/{path}", json={"data_source": "nominal", **params})
+                self.assertEqual(response.status_code, 200, response.text)
+                return response.json()
+
+            generator = post("simulate", element_type="gen", element_index=gen)
+            line = post("simulate", element_type="line", element_index=radial_line)
+            sweep = post("simulate_all")
+            self.assertEqual(sweep["load_flow_solver"], pf.LIMIT_AWARE_SOLVER)
+            self.assertEqual(sweep["total_outages_tested"], 4)
+            self.assertTrue(sweep["coverage_complete"])
+            self.assertTrue(generator["converged"], generator)
+            self.assertEqual(generator["powerfactory_slack_result"]["binding_limit"], "upper")
+            self.assertAlmostEqual(generator["powerfactory_slack_result"]["q_mvar"], 10.0, places=4)
+            self.assertEqual(line["unsupplied_load_mw"], 4.0)
+            for single, kind, idx in ((generator, "gen", gen), (line, "line", radial_line)):
+                row = find(sweep["outage_results"], kind, idx)
+                for key in ("converged", "total_violations", "unsupplied_load_mw", "powerfactory_slack_result"):
+                    self.assertEqual(single[key], row[key])
+            self.assertFalse(sweep["system_n1_secure"])
+            self.assertEqual(
+                client.post("/api/contingency/simulate", json={
+                    "data_source": "nominal", "element_type": "trafo", "element_index": 0,
+                }).status_code, 400,
+            )
+
+            candidates = mb._powerfactory_outage_candidates
+
+            def reverse_candidates(model):
+                entries, pending = candidates(model)
+                return dict(reversed(list(entries.items()))), pending
+
+            with patch.object(mb, "_powerfactory_outage_candidates", reverse_candidates):
+                reversed_sweep = post("simulate_all")
+            self.assertEqual(sweep["outage_results"], list(reversed(reversed_sweep["outage_results"])))
+            self.assertTrue(mb.app_data["net"].line.in_service.all())
+            self.assertTrue(mb.app_data["net"].gen.in_service.all())
+
+            solve = pf.solve_limit_aware
+
+            def fail_on_island(model):
+                if not model.line.at[radial_line, "in_service"]:
+                    raise RuntimeError("synthetic solver failure")
+                return solve(model)
+
+            with patch.object(pf, "solve_limit_aware", fail_on_island):
+                failed = post("simulate", element_type="line", element_index=radial_line)
+                failed_sweep = post("simulate_all")
+            self.assertFalse(failed["converged"])
+            self.assertEqual(failed["unsupplied_load_mw"], 4.0)
+            failed_row = find(failed_sweep["outage_results"], "line", radial_line)
+            self.assertFalse(failed_row["converged"])
+            self.assertEqual(failed_row["unsupplied_load_mw"], 4.0)
+            self.assertIn(failed_row["name"], failed_sweep["non_converged_outages"])
+
+            mb.app_data["net"].powerfactory_operating_point["generators"][0]["parallel_units"] = 2
+            incomplete = post("simulate_all")
+            self.assertFalse(incomplete["coverage_complete"])
+            self.assertFalse(incomplete["system_n1_secure"])
+            self.assertEqual(incomplete["untested_generator_outages"][0]["name"], "Plant")
```

</details>

<details>
<summary>Modified backend/main_backend.py</summary>

```diff
diff --git a/backend/main_backend.py b/backend/main_backend.py
index 677ad9b..0bc90b1 100644
--- a/backend/main_backend.py
+++ b/backend/main_backend.py
@@ -69,6 +69,7 @@ import time
 sys.path.append(os.path.dirname(os.path.abspath(__file__)))
 
 import load_gen_assignment as lg
+import powerfactory_load_flow as pf_flow
 import rsa_engine as rs
 import relaxation as rx
 import investigation as inv
@@ -1552,9 +1553,10 @@ class ContingencyRequest(_TimeseriesRequest):
 
     Attributes
     element_type : str
-        Either ``"line"`` or ``"trafo"``. Anything else will return HTTP 400.
+        ``"line"`` or ``"trafo"`` on standard networks. Nominal PowerFactory
+        studies accept ``"line"``, ``"gen"`` and ``"sgen"``.
     element_index : int
-        Row index in ``net.line`` or ``net.trafo`` to take out of service.
+        Row index in the selected network table to take out of service.
     load_scaling_factor : float
         Same semantics as :class:`GridRequest`.
     vm_upper_pu : float
@@ -2563,6 +2565,13 @@ def _lifespan_from_uploaded(sentinel: dict) -> bool:
         print(f"[lifespan] Could not parse uploaded network: {exc} — falling back.")
         return False
 
+    try:
+        load_flow_solver = pf_flow.solver_name(net)
+    except ValueError as exc:
+        print(f"[lifespan] Invalid PowerFactory load-flow metadata: {exc} — falling back.")
+        return False
+    limit_aware = load_flow_solver == pf_flow.LIMIT_AWARE_SOLVER
+
     # Restore the same tap policy selected at upload time.
     tap_policy = sentinel.get("tap_policy", "current")
     try:
@@ -2570,19 +2579,28 @@ def _lifespan_from_uploaded(sentinel: dict) -> bool:
     except ValueError:
         print(f"[lifespan] Invalid tap_policy in sentinel ({tap_policy!r}) — using 'current'.")
         tap_policy = "current"
+    if limit_aware:
+        tap_policy = "current"
     _apply_tap_policy(net, tap_policy, context="lifespan")
 
     # gen→sgen conversion.
-    if sentinel.get("convert_gen_to_sgen", True) and len(net.gen) > 0:
+    if not limit_aware and sentinel.get("convert_gen_to_sgen", True) and len(net.gen) > 0:
         net, created_names, kept_condensers = nl.gen_to_sgen(net)
         if created_names or kept_condensers:
             print(f"[lifespan] gen→sgen: created={created_names}, kept={kept_condensers}")
     nl.keep_own_units(net)
 
     try:
-        pp.runpp(net, algorithm="nr", calculate_voltage_angles=True)
+        if limit_aware:
+            # Validate the solve on a copy. Later studies start from the imported controls and taps.
+            pf_flow.solve_limit_aware(net)
+        else:
+            pp.runpp(net, algorithm="nr", calculate_voltage_angles=True)
         print("[lifespan] Uploaded network power flow converged.")
     except Exception as exc:
+        if limit_aware:
+            print(f"[lifespan] PowerFactory nominal power flow failed: {exc} — falling back.")
+            return False
         print(f"[lifespan] Power flow failed (non-fatal): {exc}")
 
     print("[lifespan] Generating synthetic timeseries for uploaded network...")
@@ -2594,11 +2612,13 @@ def _lifespan_from_uploaded(sentinel: dict) -> bool:
     initial_meas = measurements[timestamps[0]]
     subs = get_substation_names(net)
     substations.extend(subs)
-    net, _ = lg.assign_load_values_from_measurements(net, initial_meas, subs)
-    net, _ = lg.assign_generators_values_from_measurements(net, initial_meas, subs)
+    if not limit_aware:
+        net, _ = lg.assign_load_values_from_measurements(net, initial_meas, subs)
+        net, _ = lg.assign_generators_values_from_measurements(net, initial_meas, subs)
 
     grid_profile = sentinel.get("grid_profile", {})
     grid_profile["tap_policy"] = tap_policy
+    grid_profile["load_flow_solver"] = load_flow_solver
     # Re-extract vm limits from the live net in case the sentinel was written
     # before the vm-limit extraction fix was in place.
     _vm_lower, _vm_upper = _extract_vm_limits(net)
@@ -3300,6 +3320,7 @@ async def get_grid_constants_endpoint():
         "description": profile.get("description", ""),
         "voltage_level_kv": profile.get("voltage_level_kv", 0.0),
         "load_scaling_max": profile.get("load_scaling_max", 4.0),
+        "load_flow_solver": profile.get("load_flow_solver", pf_flow.STANDARD_SOLVER),
         # Network proposals, so the agent knows what it can study.
         "proposals": [{"id": pid, "edits": list(p["summary"]["edits"])}
                       for pid, p in (app_data.get("proposals") or {}).items()],
@@ -4256,19 +4277,16 @@ async def upload_network(
                 net = from_ucte(probe_path)
         except Exception as exc:
             raise HTTPException(status_code=400, detail=f"Could not parse {ext} file: {exc}")
-    stored_path = _persist_uploaded_bytes(
-        SYSTEMS_DIR,
-        file.filename,
-        content,
-        "uploaded_system",
-        ext,
-    )
-
     try:
         tap_policy_norm = _normalize_tap_policy(tap_policy)
+        load_flow_solver = pf_flow.solver_name(net)
     except ValueError as exc:
         raise HTTPException(status_code=400, detail=str(exc))
 
+    limit_aware = load_flow_solver == pf_flow.LIMIT_AWARE_SOLVER
+    if limit_aware:
+        tap_policy_norm = "current"
+        convert_gen_to_sgen = False
     _apply_tap_policy(net, tap_policy_norm, context="upload")
 
     # Optionally convert net.gen (PV-bus) → net.sgen for OPF/flexibility tools.
@@ -4293,11 +4311,17 @@ async def upload_network(
             gen_conversion_note = " " + " ".join(parts)
             print(f"[upload] gen→sgen conversion: {created_names}, kept condensers: {kept_condensers}")
 
-    # Run NR power flow to initialise operating point (non-fatal if it fails).
+    # A tagged export must solve with its own method before it is accepted.
     try:
-        pp.runpp(net, algorithm="nr", calculate_voltage_angles=True)
-    except Exception:
-        pass
+        if limit_aware:
+            pf_flow.solve_limit_aware(net)
+        else:
+            pp.runpp(net, algorithm="nr", calculate_voltage_angles=True)
+    except Exception as exc:
+        if limit_aware:
+            raise HTTPException(status_code=422, detail=f"PowerFactory nominal load flow failed: {exc}") from exc
+
+    stored_path = _persist_uploaded_bytes(SYSTEMS_DIR, file.filename, content, "uploaded_system", ext)
 
     # bus_name_map for the response; handles empty strings from MATPOWER networks.
     bus_name_map = {
@@ -4362,6 +4386,7 @@ async def upload_network(
         "profile_name": "uploaded_system",
         "source": ext.lstrip("."),
         "tap_policy": tap_policy_norm,
+        "load_flow_solver": load_flow_solver,
         "measurement_source": "synthetic",
         "vm_lower": _vm_lower,
         "vm_upper": _vm_upper,
@@ -4437,7 +4462,9 @@ async def upload_network(
         "bus_names": bus_names,
         "active_bus_names": active_bus_names,
         "stored_path": stored_path,
-        "note": f"Network loaded.{gen_conversion_note}{ybus_note}",
+        "note": ("Network loaded with the PowerFactory limit-aware solver."
+                 if limit_aware else "Network loaded.") + gen_conversion_note + ybus_note,
+        "load_flow_solver": load_flow_solver,
         "restored": {"proposals": _restore_proposals_after_upload()},
         "n_sgens": len(net.sgen),
         "n_gens_remaining": len(net.gen),
@@ -4592,8 +4619,12 @@ async def network_snapshot(request: _TimeseriesRequest = _TimeseriesRequest()):
     net_copy = copy.deepcopy(_net_for(request))
     net_copy, _ = _assign_tick(net_copy, meas_df, current_ts, _dataset_of(request))
     pg_max = _pg_max_for(request, net_copy)
+    load_flow_solver = pf_flow.solver_name(net_copy) if current_ts == nom.NOMINAL else pf_flow.STANDARD_SOLVER
     try:
-        pp.runpp(net_copy)
+        if load_flow_solver == pf_flow.LIMIT_AWARE_SOLVER:
+            net_copy = pf_flow.solve_limit_aware(net_copy)
+        else:
+            pp.runpp(net_copy)
         solved = bool(net_copy.converged)
     except Exception:  # noqa: BLE001 — reported as unknown below
         solved = False
@@ -4613,9 +4644,13 @@ async def network_snapshot(request: _TimeseriesRequest = _TimeseriesRequest()):
     # bus of the same name at all. The bus is known here; reporting it removes
     # the guess.
     generators = []
+    if load_flow_solver == pf_flow.LIMIT_AWARE_SOLVER:
+        outage_assets, _ = _powerfactory_outage_candidates(net_copy)
+    else:
+        outage_assets = None
     if not net_copy.sgen.empty:
         key_col = "substation_name" if "substation_name" in net_copy.sgen.columns else "name"
-        for _, row in net_copy.sgen.iterrows():
+        for gen_idx, row in net_copy.sgen.iterrows():
             bus_id = int(row["bus"])
             name = str(row.get(key_col) or "").strip() or f"Bus_{bus_id}"
             on = bool(row.get("in_service", True))
@@ -4628,6 +4663,8 @@ async def network_snapshot(request: _TimeseriesRequest = _TimeseriesRequest()):
                 "Qg_mvar": (_safe_float(row.get("q_mvar") or 0.0) or 0.0) if on else 0.0,
                 "Pg_max_mw": _safe_float(pg_max[name]) if name in pg_max else None,
                 "Pg_min_mw": 0.0,
+                **({"element_type": "sgen", "element_index": int(gen_idx),
+                    "n1_eligible": ("sgen", int(gen_idx)) in outage_assets} if outage_assets is not None else {}),
                 **({} if on else {"in_service": False}),
             })
     if not net_copy.gen.empty:
@@ -4647,6 +4684,8 @@ async def network_snapshot(request: _TimeseriesRequest = _TimeseriesRequest()):
                 "vm_setpoint_pu": _safe_float(row.get("vm_pu")),
                 "Pg_max_mw": _safe_float(row.get("max_p_mw") or 0.0) or 0.0,
                 "Pg_min_mw": _safe_float(row.get("min_p_mw") or 0.0) or 0.0,
+                **({"element_type": "gen", "element_index": int(gen_idx),
+                    "n1_eligible": ("gen", int(gen_idx)) in outage_assets} if outage_assets is not None else {}),
             })
 
     # --- Loads: read from assigned p_mw / q_mvar columns directly ---
@@ -4700,6 +4739,7 @@ async def network_snapshot(request: _TimeseriesRequest = _TimeseriesRequest()):
             "total_losses_mw": losses,
         },
         "power_flow_converged": solved,
+        "load_flow_solver": load_flow_solver,
         **({} if solved else {"note": "The power flow did not converge: reactive output of "
                                       "voltage-controlled units, the external grid's reactive "
                                       "exchange and the losses are unknown; import is load minus "
@@ -5025,13 +5065,21 @@ def _run_rsa_snapshot(timestamp: str, request: GridRequest, applied: tuple | Non
     net_copy, pg_max = _prepared_net(timestamp, request, applied)
 
     _vlo, _vhi, _mll, _mtl = _effective_thresholds(request)
-    net_calculated, df_results_rsa = rs.real_time_security_assessment(
-        net_copy, timestamp,
-        vm_lower=_vlo,
-        vm_upper=_vhi,
-        max_line_loading_pct=_mll,
-        max_trafo_loading_pct=_mtl,
-    )
+    load_flow_solver = pf_flow.solver_name(net_copy) if timestamp == nom.NOMINAL else pf_flow.STANDARD_SOLVER
+    solver_options = {"solve": pf_flow.solve_limit_aware} if load_flow_solver == pf_flow.LIMIT_AWARE_SOLVER else {}
+    try:
+        net_calculated, df_results_rsa = rs.real_time_security_assessment(
+            net_copy, timestamp,
+            vm_lower=_vlo,
+            vm_upper=_vhi,
+            max_line_loading_pct=_mll,
+            max_trafo_loading_pct=_mtl,
+            **solver_options,
+        )
+    except (RuntimeError, ValueError) as exc:
+        if not solver_options:
+            raise
+        raise HTTPException(status_code=503, detail=f"PowerFactory nominal load flow failed: {exc}") from exc
 
     # Guard against serialization crash when power flow did not converge.
     # pandapower leaves NaN values in res_bus after a failed run; json.dumps
@@ -5158,6 +5206,7 @@ def _run_rsa_snapshot(timestamp: str, request: GridRequest, applied: tuple | Non
         "secure": len(violations_json) == 0,
         "converged": True,
         "violations": violations_json, "all_voltages": all_voltages,
+        "load_flow_solver": load_flow_solver,
         "all_line_loading": all_line_loading, "all_trafo_loading": all_trafo_loading,
         "gen_dispatch": gen_dispatch,
         "total_load_mw": total_load_mw,
@@ -6691,6 +6740,20 @@ async def element_timeseries_scan(request: ElementTimeseriesRequest):
     }
 
 
+def _powerfactory_outage_candidates(net) -> tuple[dict, list]:
+    generators, pending = pf_flow.generator_outages(net)
+    candidates = {("line", int(idx)): _line_display_name(net, int(idx)) for idx in net.line.index}
+    candidates.update(generators)
+    live_buses = net.bus.index[net.bus.in_service.astype(bool)]
+    live = {}
+    for (kind, idx), name in candidates.items():
+        row = net[kind].loc[idx]
+        ends = (row.from_bus, row.to_bus) if kind == "line" else (row.bus,)
+        if row.in_service and all(bus in live_buses for bus in ends):
+            live[kind, idx] = name
+    return live, pending
+
+
 def _supply_lost(net, element_type: str, element_index: int) -> dict:
     """Which buses the outage leaves without a path to a source.
 
@@ -6736,19 +6799,12 @@ def _supply_lost(net, element_type: str, element_index: int) -> dict:
 async def simulate_contingency(request: ContingencyRequest):
     """Single-element N-1 outage simulation *without* corrective action.
 
-    Takes one specific line or transformer out of service, runs the
-    power flow, and reports whatever violations appear. Used by the
-    *"Simulate Single Outage"* button in the UI.
-
-    For the full sweep across every line + transformer, use
-    ``/api/contingency/simulate_all`` instead — it is ~40× cheaper
-    than calling this endpoint in a loop.
+    Simulates a line or transformer on standard networks, or a line or
+    generator on an eligible PowerFactory export at Nominal point.
 
     No optimization is performed — see ``/api/contingency/optimize`` for
     the cure-the-blackout variant.
     """
-    _check_outage_element(request.element_type, request.element_index, _net_for(request))
-
     applied = None
     if request.option:
         # The outage with a corrective option applied: at its moment, or held to a later one.
@@ -6756,6 +6812,9 @@ async def simulate_contingency(request: ContingencyRequest):
         applied = (stored, option, held)
     current_ts = _resolve_tick(request.data_source, request.timestamp)
     net_copy = copy.deepcopy(_net_for(request))
+    limit_aware = current_ts == nom.NOMINAL and pf_flow.solver_name(net_copy) == pf_flow.LIMIT_AWARE_SOLVER
+    if not limit_aware:
+        _check_outage_element(request.element_type, request.element_index, net_copy)
     measurement_prod_cons = prepare_measurement_df(_lookup_measurement_df(current_ts, request.data_source))
 
     net_copy, _ = _assign_tick(net_copy, measurement_prod_cons, current_ts, _dataset_of(request))
@@ -6766,23 +6825,38 @@ async def simulate_contingency(request: ContingencyRequest):
     def echoed(result: dict) -> dict:
         return {**result, "option": _option_echo(applied[0], applied[1], current_ts, applied[2])} if applied else result
 
-    if request.element_type == "line":
-        net_copy.line.at[request.element_index, "in_service"] = False
-    elif request.element_type == "trafo":
-        net_copy.trafo.at[request.element_index, "in_service"] = False
+    outage = (request.element_type, request.element_index)
+    if limit_aware:
+        candidates, _ = _powerfactory_outage_candidates(net_copy)
+        if outage not in candidates:
+            raise HTTPException(status_code=400, detail=(
+                "Nominal PowerFactory contingencies require an eligible in-service line, gen, or sgen. "
+                "Use the nominal network snapshot to find generator outage indices."
+            ))
+    net_copy[outage[0]].at[outage[1], "in_service"] = False
+    solver_options = {"solve": pf_flow.solve_limit_aware} if limit_aware else {}
+    supply = _supply_lost(net_copy, *outage)
+    results_context = {"load_flow_solver": pf_flow.LIMIT_AWARE_SOLVER,
+                       "outage_name": candidates[outage]} if limit_aware else {}
+    solve_error = None
 
     try:
         # The screen's tolerance (solver precision), so one outage reads the same here and in the screen.
-        df_results_ca, _ = ca.contingency_assessment_single(
+        df_results_ca, solved_net = ca.contingency_assessment_single(
             net_copy, request.element_type, request.element_index, current_ts,
             vm_lower=request.vm_lower_pu - _SCREEN_VM_TOL,
             vm_upper=request.vm_upper_pu + _SCREEN_VM_TOL,
             max_line_loading_pct=request.max_line_loading_pct + _SCREEN_LOADING_TOL,
             max_trafo_loading_pct=request.max_trafo_loading_pct + _SCREEN_LOADING_TOL,
+            **solver_options,
         )
+    except (RuntimeError, ValueError) as exc:
+        if not limit_aware:
+            raise HTTPException(status_code=500, detail=f"Failed: {exc}") from exc
+        solve_error = str(exc)
+        solved_net, df_results_ca = None, pd.DataFrame()
     except Exception as e:
         raise HTTPException(status_code=500, detail=f"Failed: {str(e)}")
-    supply = _supply_lost(net_copy, request.element_type, request.element_index)
     # Load cut off is not a limit violation, but the outage is not secure.
     cuts_load = (supply.get("unsupplied_load_mw") or 0.0) > 1e-6
 
@@ -6791,23 +6865,26 @@ async def simulate_contingency(request: ContingencyRequest):
     # The engine returns an empty violation table when the post-outage power
     # flow does not converge, which this endpoint used to report as secure —
     # an outage that collapses the system, presented as harmless.
-    if not getattr(net_copy, "converged", True):
+    if solved_net is None or not getattr(solved_net, "converged", True):
         return echoed({"timestamp": current_ts, "system_secure": False, "converged": False,
                 "total_violations": None, "violations": [],
-                "message": "The power flow did not converge after this outage — the "
-                           "system has no stable operating point without this element. "
-                           "Treat it as insecure.",
+                "message": "The power flow did not converge after this outage. Treat it as insecure.",
+                **({"solve_error": solve_error} if solve_error else {}),
                 "data_source": _dataset_label(request),
                 "thresholds_used": _thresholds_used(request),
+                **results_context,
                 **supply})
 
+    if limit_aware:
+        results_context["powerfactory_slack_result"] = solved_net.get("powerfactory_slack_result")
     if df_results_ca.empty:
-        return echoed({"timestamp": current_ts, "system_secure": not cuts_load, "total_violations": 0,
+        return echoed({"timestamp": current_ts, "system_secure": not cuts_load, "total_violations": 0, "converged": True,
                 "violations": [],
                 **({"message": f"No limit breaks, but the outage cuts off {supply['unsupplied_load_mw']:g} MW of "
                                "load: not secure."} if cuts_load else {}),
                 "data_source": _dataset_label(request),
                 "thresholds_used": _thresholds_used(request),
+                **results_context,
                 **supply})
 
     element_names = []
@@ -6828,10 +6905,11 @@ async def simulate_contingency(request: ContingencyRequest):
 
     # Placeholder: publish_ca_results(df_results_ca, current_ts, topic="topic6913"...)
 
-    return echoed({"timestamp": current_ts, "system_secure": False, "total_violations": len(df_results_ca),
+    return echoed({"timestamp": current_ts, "system_secure": False, "total_violations": len(df_results_ca), "converged": True,
             "violations": df_results_ca.to_dict(orient="records"),
             "data_source": _dataset_label(request),
             "thresholds_used": _thresholds_used(request),
+            **results_context,
             **supply})
 
 
@@ -6858,93 +6936,102 @@ def _load_cut_off(net) -> tuple[list[str], float]:
 
 def _n1_sweep(net_copy, current_ts: str, vm_lower: float, vm_upper: float,
               max_line_loading_pct: float, max_trafo_loading_pct: float) -> dict:
-    """Every single outage of an in-service line or transformer, one power
-    flow each, on `net_copy` as prepared (an operating point, maybe a dispatch
-    applied, maybe a branch already out). Returns the counts, the violation
-    rows (each with its `outage_cause`), the outages that did not converge, and
-    the outages that cut load off (`outages_disconnecting_load`: buses and MW) —
-    not limit violations, but not secure either."""
+    """Screen the eligible outages at the prepared operating point."""
     all_violations: list[dict] = []
     outages_with_violations = 0
-    total_tested = 0
-    # Outages after which the power flow did not converge, or the assessment
-    # failed. They used to count as zero violations — i.e. as secure.
     non_converged_outages: list[str] = []
     disconnecting: list[dict] = []
-    live_buses = net_copy.bus.index[net_copy.bus["in_service"].astype(bool)]
-
-    for el_type, table, ends in (("line", net_copy.line, ("from_bus", "to_bus")),
-                                 ("trafo", net_copy.trafo, ("hv_bus", "lv_bus"))):
-        # A branch already out of service is not a contingency. It used to be
-        # "tested" and then put back *in* service for the rest of the sweep.
-        # Nor is one whose bus is out (an island an earlier outage left, N-1-1).
-        live = table["in_service"].astype(bool) & table[ends[0]].isin(live_buses) & table[ends[1]].isin(live_buses)
-        for idx in table.index[live]:
-            total_tested += 1
-            table.at[idx, "in_service"] = False
-            try:
-                # Beyond solver precision only: a unit holding exactly the band's
-                # edge read as "1.05 p.u. above 1.05" after every outage.
-                df_results_ca, _ = ca.contingency_assessment_single(
-                    net_copy, el_type, idx, current_ts,
-                    vm_lower=vm_lower - _SCREEN_VM_TOL,
-                    vm_upper=vm_upper + _SCREEN_VM_TOL,
-                    max_line_loading_pct=max_line_loading_pct + _SCREEN_LOADING_TOL,
-                    max_trafo_loading_pct=max_trafo_loading_pct + _SCREEN_LOADING_TOL,
-                )
-            except Exception:
-                # One bad outage must not abort the sweep — but it is reported.
-                table.at[idx, "in_service"] = True
-                non_converged_outages.append(
-                    _line_display_name(net_copy, int(idx)) if el_type == "line"
-                    else _trafo_display_name(net_copy, int(idx)))
-                continue
-            converged = getattr(net_copy, "converged", True)
-            lost_buses, lost_mw = _load_cut_off(net_copy) if converged else ([], 0.0)
+    outage_results: list[dict] = []
+    limit_aware = current_ts == nom.NOMINAL and pf_flow.solver_name(net_copy) == pf_flow.LIMIT_AWARE_SOLVER
+    if limit_aware:
+        candidates, pending = _powerfactory_outage_candidates(net_copy)
+        solver_options = {"solve": pf_flow.solve_limit_aware}
+    else:
+        candidates = {}
+        live_buses = net_copy.bus.index[net_copy.bus["in_service"].astype(bool)]
+        for kind, ends, label in (("line", ("from_bus", "to_bus"), _line_display_name),
+                                  ("trafo", ("hv_bus", "lv_bus"), _trafo_display_name)):
+            table = net_copy[kind]
+            live = table.in_service.astype(bool) & table[ends[0]].isin(live_buses) & table[ends[1]].isin(live_buses)
+            candidates.update({(kind, int(idx)): label(net_copy, int(idx)) for idx in table.index[live]})
+        solver_options = {}
+
+    for (kind, idx), name in candidates.items():
+        # The limit-aware solver copies its input before touching any results,
+        # taps or controllers. Only this service flag needs to be restored.
+        table = net_copy[kind]
+        table.at[idx, "in_service"] = False
+        lost_buses, lost_mw = [], 0.0
+        solve_error = None
+        try:
+            if limit_aware:
+                supply = _supply_lost(net_copy, kind, idx)
+                lost_buses = supply.get("unsupplied_buses", [])
+                lost_mw = supply.get("unsupplied_load_mw", 0.0)
+            df_results_ca, solved = ca.contingency_assessment_single(
+                net_copy, kind, idx, current_ts,
+                vm_lower=vm_lower - _SCREEN_VM_TOL,
+                vm_upper=vm_upper + _SCREEN_VM_TOL,
+                max_line_loading_pct=max_line_loading_pct + _SCREEN_LOADING_TOL,
+                max_trafo_loading_pct=max_trafo_loading_pct + _SCREEN_LOADING_TOL,
+                **solver_options,
+            )
+            converged = bool(getattr(solved, "converged", True))
+            if not limit_aware and converged:
+                lost_buses, lost_mw = _load_cut_off(solved)
+        except Exception as exc:
+            # One failed outage must not abort the sweep.
+            converged = False
+            solve_error = str(exc)
+        finally:
             table.at[idx, "in_service"] = True
-            if not converged:
-                non_converged_outages.append(
-                    _line_display_name(net_copy, int(idx)) if el_type == "line"
-                    else _trafo_display_name(net_copy, int(idx)))
-                continue
-            if lost_buses:
-                disconnecting.append({"outage": _line_display_name(net_copy, int(idx)) if el_type == "line"
-                                      else _trafo_display_name(net_copy, int(idx)),
-                                      "buses": lost_buses, "load_mw": lost_mw})
-
-            if isinstance(df_results_ca, list):
-                df_results_ca = pd.DataFrame(df_results_ca)
-            if df_results_ca.empty:
-                continue
 
-            outages_with_violations += 1
-            # Map each violation's raw index to a readable bus/line/trafo name.
-            element_names = []
-            for _, row in df_results_ca.iterrows():
-                v_idx = int(row["violation_element_index"])
-                if row["violation_type"] == "bus_vm_pu":
-                    name = _bus_display_name(net_copy, v_idx)
-                elif row["violation_type"] == "line_loading":
-                    name = _line_display_name(net_copy, v_idx)
-                elif row["violation_type"] == "trafo_loading":
-                    name = _trafo_display_name(net_copy, v_idx)
-                else:
-                    name = f"Element_{v_idx}"
-                element_names.append(name)
+        if lost_mw > 1e-6:
+            disconnecting.append({"outage": name, "buses": lost_buses, "load_mw": lost_mw})
+        if limit_aware:
+            outage_results.append({
+                "element_type": kind, "element_index": idx, "name": name,
+                "converged": converged, "unsupplied_load_mw": lost_mw,
+                "total_violations": len(df_results_ca) if converged else None,
+                **({"powerfactory_slack_result": solved.get("powerfactory_slack_result")} if converged else {}),
+                **({"solve_error": solve_error} if solve_error else {}),
+            })
+        if not converged:
+            non_converged_outages.append(name)
+            continue
 
-            df_results_ca["element_name"] = element_names
-            df_results_ca["timestamp"] = df_results_ca["timestamp"].astype(str)
-            _oc = (_line_display_name(net_copy, int(idx)) if el_type == "line"
-                   else _trafo_display_name(net_copy, int(idx)))
-            df_results_ca["outage_cause"] = _oc
-            if "value" in df_results_ca.columns:
-                df_results_ca["value"] = df_results_ca["value"].round(3)
-            all_violations.extend(df_results_ca.to_dict(orient="records"))
+        if isinstance(df_results_ca, list):
+            df_results_ca = pd.DataFrame(df_results_ca)
+        if df_results_ca.empty:
+            continue
 
-    return {"total_outages_tested": total_tested, "total_outages_causing_violations": outages_with_violations,
-            "total_violations": len(all_violations), "violations": all_violations,
-            "non_converged_outages": non_converged_outages,
-            "total_outages_disconnecting_load": len(disconnecting), "outages_disconnecting_load": disconnecting}
+        outages_with_violations += 1
+        element_names = []
+        for _, row in df_results_ca.iterrows():
+            v_idx = int(row["violation_element_index"])
+            if row["violation_type"] == "bus_vm_pu":
+                element_names.append(_bus_display_name(net_copy, v_idx))
+            elif row["violation_type"] == "line_loading":
+                element_names.append(_line_display_name(net_copy, v_idx))
+            elif row["violation_type"] == "trafo_loading":
+                element_names.append(_trafo_display_name(net_copy, v_idx))
+            else:
+                element_names.append(f"Element_{v_idx}")
+        df_results_ca["element_name"] = element_names
+        df_results_ca["timestamp"] = df_results_ca["timestamp"].astype(str)
+        df_results_ca["outage_cause"] = name
+        if not limit_aware and "value" in df_results_ca.columns:
+            df_results_ca["value"] = df_results_ca["value"].round(3)
+        all_violations.extend(df_results_ca.to_dict(orient="records"))
+
+    result = {"total_outages_tested": len(candidates), "total_outages_causing_violations": outages_with_violations,
+              "total_violations": len(all_violations), "violations": all_violations,
+              "non_converged_outages": non_converged_outages,
+              "total_outages_disconnecting_load": len(disconnecting), "outages_disconnecting_load": disconnecting}
+    if limit_aware:
+        result.update(load_flow_solver=pf_flow.LIMIT_AWARE_SOLVER, outage_results=outage_results,
+                      untested_generator_outages=pending, coverage_complete=not pending)
+    return result
 
 
 @app.post("/api/contingency/simulate_all")
@@ -6952,19 +7039,17 @@ def _n1_sweep(net_copy, current_ts: str, vm_lower: float, vm_upper: float,
 async def simulate_all_contingencies(request: ContingencySweepRequest):
     """Full N-1 sweep in a single backend call.
 
-    Equivalent to calling ``/api/contingency/simulate`` once per line and
-    once per transformer, but condensed into one HTTP round-trip and
-    one ``deepcopy`` of the base net. This replaces the frontend's
-    40-iteration Python loop, which previously caused a ~6-second stall
-    on the UI every time the user clicked *Simulate All Contingencies*.
+    Equivalent to calling ``/api/contingency/simulate`` for each eligible
+    outage in the selected study, condensed into one HTTP round-trip.
 
     Pipeline
     --------
     1. Deep-copy the base net and apply measurements + load scaling **once**
        (and renewable scaling, then a corrective option if one is named).
-    2. ``_n1_sweep``: for each in-service line and transformer whose buses are
-       in service, switch it out, run the power flow, tag the violations with
-       their ``outage_cause``, note the load the outage cuts off, restore it.
+    2. Switch out each eligible element, run the power flow, and report the
+       violations, failed solves, and load cut off. Nominal PowerFactory
+       studies screen lines and generators. Standard studies screen lines
+       and transformers.
 
     Response shape
     --------------
@@ -6981,9 +7066,8 @@ async def simulate_all_contingencies(request: ContingencySweepRequest):
 
     Notes
     -----
-    * Uses one shared ``net_copy`` and toggles ``in_service`` rather than
-      re-copying per iteration. The CA engine is read-only w.r.t.
-      anything else on the net, so this is safe.
+    * The nominal PowerFactory solver solves a fresh copy for each outage,
+      keeping tap and controller changes local to that outage.
     * An outage whose power flow fails (or whose assessment raises) is listed
       in ``non_converged_outages`` and makes the system not N-1 secure — never
       counted as zero violations.
@@ -7021,13 +7105,14 @@ async def simulate_all_contingencies(request: ContingencySweepRequest):
     all_violations, non_converged_outages = sweep["violations"], sweep["non_converged_outages"]
     total_tested, outages_with_violations = sweep["total_outages_tested"], sweep["total_outages_causing_violations"]
     disconnecting = sweep["outages_disconnecting_load"]
+    coverage_complete = sweep.get("coverage_complete", True)
 
     return {
         "timestamp": current_ts,
         "total_outages_tested": total_tested,
         "total_outages_causing_violations": outages_with_violations,
         "total_violations": len(all_violations),
-        "system_n1_secure": len(all_violations) == 0 and not non_converged_outages and not disconnecting,
+        "system_n1_secure": coverage_complete and not all_violations and not non_converged_outages and not disconnecting,
         "n_non_converged_outages": len(non_converged_outages),
         "non_converged_outages": non_converged_outages,
         # Outages that cut load off: no limit breaks on a bus with no supply, but it is lost.
@@ -7036,6 +7121,8 @@ async def simulate_all_contingencies(request: ContingencySweepRequest):
         "violations": all_violations,
         "data_source": _dataset_label(request),
         "thresholds_used": _thresholds_used(request),
+        **({key: sweep[key] for key in ("load_flow_solver", "outage_results", "coverage_complete",
+                                       "untested_generator_outages")} if "load_flow_solver" in sweep else {}),
         # The corrective option this screen ran with, applied — not the schedule.
         **({"option": screened_with} if screened_with else {}),
     }
```

</details>

<details>
<summary>Modified backend/rsa_engine.py</summary>

```diff
diff --git a/backend/rsa_engine.py b/backend/rsa_engine.py
index b881194..287ae4f 100644
--- a/backend/rsa_engine.py
+++ b/backend/rsa_engine.py
@@ -66,6 +66,8 @@ def real_time_security_assessment(
     vm_upper: float = 1.05,
     max_line_loading_pct: float = 90.0,
     max_trafo_loading_pct: float = 90.0,
+    *,
+    solve=None,
 ):
     """
     Perform Real-Time Security Assessment (RSA) on a given pandapower network.
@@ -84,6 +86,8 @@ def real_time_security_assessment(
         Thermal overload threshold for lines in percent (default 90.0).
     max_trafo_loading_pct : float
         Thermal overload threshold for transformers in percent (default 90.0).
+    solve : callable, optional
+        Load-flow solver returning the solved network. Defaults to in-place pandapower.
 
     Returns
     -------
@@ -115,13 +119,16 @@ def real_time_security_assessment(
 
     # -------------------- Step 1: Run Base Case Power Flow Analysis --------------------
     print("[1] Running base case power flow...")
-    try:
-        pp.runpp(net)
-        print("    ✅ Power flow successful.\n")
-    except Exception as e:
-        print("    ❌ Power flow did not converge.")
-        print("    Error:", str(e))
-        return net, results
+    if solve is not None:
+        net = solve(net)
+    else:
+        try:
+            pp.runpp(net)
+        except Exception as e:
+            print("    ❌ Power flow did not converge.")
+            print("    Error:", str(e))
+            return net, results
+    print("    ✅ Power flow successful.\n")
 
     # -------------------- Step 2: Voltage Violation Check --------------------
     print("[2] Checking for voltage violations...")
```

</details>

<details>
<summary>Modified backend/ca_engine.py</summary>

```diff
diff --git a/backend/ca_engine.py b/backend/ca_engine.py
index 147c552..fad02a4 100644
--- a/backend/ca_engine.py
+++ b/backend/ca_engine.py
@@ -16,6 +16,8 @@ def contingency_assessment_single(
     vm_upper: float = 1.05,
     max_line_loading_pct: float = 90.0,
     max_trafo_loading_pct: float = 90.0,
+    *,
+    solve=None,
 ):
     """
     Perform a single N-1 contingency assessment for a specified network element.
@@ -24,11 +26,11 @@ def contingency_assessment_single(
     ----------
     net : pandapowerNet
         The network with the element already switched out by the caller (it
-        is solved in place).
+        is solved in place by default).
     element : str
-        Type of element to be taken out of service: "line" or "trafo".
+        Type of element taken out of service: "line", "trafo", "gen", or "sgen".
     element_index : int
-        Index of the element (line/trafo) in `net.line` or `net.trafo`.
+        Index in the network table for the element type.
     timestamp : str
         Time label for storing results (e.g., '2025-06-19 15:30:00').
     vm_lower : float
@@ -39,6 +41,8 @@ def contingency_assessment_single(
         Thermal overload threshold for lines in percent (default 90.0).
     max_trafo_loading_pct : float
         Thermal overload threshold for transformers in percent (default 90.0).
+    solve : callable, optional
+        Alternative load-flow solver returning the solved network.
 
     Returns
     -------
@@ -63,11 +67,15 @@ def contingency_assessment_single(
     max_trafo_loading = max_trafo_loading_pct
 
     # Attempt power flow
-    try:
-        pp.runpp(net)
-        pf_converged = True
-    except LoadflowNotConverged:
-        pf_converged = False
+    if solve is not None:
+        net = solve(net)
+        pf_converged = bool(net.converged)
+    else:
+        try:
+            pp.runpp(net)
+            pf_converged = True
+        except LoadflowNotConverged:
+            pf_converged = False
 
     # If PF did not converge → return empty result
     if not pf_converged:
```

</details>

<details>
<summary>Modified llm_agent/agent/system_prompt.py</summary>

```diff
diff --git a/llm_agent/agent/system_prompt.py b/llm_agent/agent/system_prompt.py
index ab7561c..92064ca 100644
--- a/llm_agent/agent/system_prompt.py
+++ b/llm_agent/agent/system_prompt.py
@@ -389,9 +389,13 @@ goes dark", read `unsupplied_buses` and `supply_analysis` from its result — do
 out islanding by tracing the network with repeated lookups. Zero violations does not mean nothing \
 was islanded: an unsupplied bus has no voltage to violate. Call `optimize_contingency` only \
 if the user explicitly asks for corrective dispatch.
+For a generator outage on a limit-aware PowerFactory export at Nominal point, use the eligible \
+generator's element type and index from a nominal get_current_conditions lookup.
 
 8. **"Which contingency is worst" / "N-1 security"** → `simulate_all_contingencies`. Do NOT loop \
 `simulate_contingency` manually — the `simulate_all` endpoint is far more efficient.
+For a nominal PowerFactory sweep, report any untested_generator_outages when coverage_complete \
+is false. A sweep with unresolved coverage cannot establish N-1 security.
 
 9. **"KPIs over the evening / next hours / the forecast"** → `kpis_over_time` (`data_source=\
 'forecasts'` for the forecast; a window of up to 48 h, at most 12 moments). Its progress is shown.
```

</details>

<details>
<summary>Modified llm_agent/agent/tool_schemas.py</summary>

```diff
diff --git a/llm_agent/agent/tool_schemas.py b/llm_agent/agent/tool_schemas.py
index 4e7f86b..7116beb 100644
--- a/llm_agent/agent/tool_schemas.py
+++ b/llm_agent/agent/tool_schemas.py
@@ -250,7 +250,8 @@ _run_rsa = genai.types.FunctionDeclaration(
 _simulate_contingency = genai.types.FunctionDeclaration(
     name="simulate_contingency",
     description=(
-        "Simulate a single N-1 contingency (one line or transformer outage). "
+        "Simulate a single N-1 contingency. For a limit-aware PowerFactory export at Nominal point, "
+        "use a line or an eligible generator. Standard studies cover lines and transformers. "
         "Returns whether the system remains secure and any resulting violations."
     ),
     parameters=genai.types.Schema(
@@ -259,13 +260,14 @@ _simulate_contingency = genai.types.FunctionDeclaration(
             "option": genai.types.Schema(type=genai.types.Type.STRING, description=_OPTION_DESC),
             "element_type": genai.types.Schema(
                 type=genai.types.Type.STRING,
-                description=_ELEMENT_TYPE_DESC,
+                description="'line' or 'trafo' for standard studies; 'line', 'gen', or 'sgen' for nominal PowerFactory studies.",
             ),
             "element_index": genai.types.Schema(
                 type=genai.types.Type.INTEGER,
                 description=(
                     "Zero-based index of the element to take out of service."
-                    " Get it from locate_network_element; never guess it."
+                    " Get branch indices from locate_network_element. For a generator, use the "
+                    "element_type and element_index of its n1_eligible row in the nominal get_current_conditions result. Never guess."
                 ),
             ),
             "load_scaling_factor": genai.types.Schema(
@@ -296,7 +298,9 @@ _simulate_contingency = genai.types.FunctionDeclaration(
 _simulate_all_contingencies = genai.types.FunctionDeclaration(
     name="simulate_all_contingencies",
     description=(
-        "Run a full N-1 security sweep across all lines and transformers. "
+        "Run a full N-1 security sweep. At Nominal point, limit-aware PowerFactory exports "
+        "screen lines and eligible generators and report any untested generator outages. "
+        "Standard studies screen lines and transformers. "
         "Returns whether the system is N-1 secure, total outages tested, "
         "number causing violations, and the full violation table. "
         "Use this when the user asks 'which contingency is worst' or "
```

</details>

<details>
<summary>Modified llm_agent/agent/tools.py</summary>

```diff
diff --git a/llm_agent/agent/tools.py b/llm_agent/agent/tools.py
index 928463e..1f65731 100644
--- a/llm_agent/agent/tools.py
+++ b/llm_agent/agent/tools.py
@@ -416,8 +416,8 @@ def simulate_contingency(
     """
     POST /api/contingency/simulate
 
-    element_type: "line" or "trafo"
-    element_index: 0-22 for lines, 0-15 for trafos
+    element_type: line or trafo; nominal PowerFactory studies use line, gen, or sgen.
+    element_index: the row index in the selected table.
     vm_upper_pu / vm_lower_pu: voltage violation thresholds in p.u.
     max_line_loading_pct / max_trafo_loading_pct: thermal overload thresholds.
 
```

</details>
