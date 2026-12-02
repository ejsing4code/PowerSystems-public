import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import pandapower as pp
from pandapower.auxiliary import LoadflowNotConverged

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import load_flow_solver as limits
import load_flow_limits as limit_capture
from operating_point import compare_operating_point


class LoadFlowLimitTests(unittest.TestCase):
    def setUp(self):
        self.net = pp.create_empty_network(sn_mva=100)
        self.bus = pp.create_bus(self.net, 110)
        remote = pp.create_bus(self.net, 110)
        pp.create_ext_grid(self.net, self.bus, name="External grid")
        pp.create_line_from_parameters(self.net, self.bus, remote, 10, 0.1, 0.4, 0, 1)
        pp.create_gen(self.net, remote, p_mw=10, vm_pu=1, min_p_mw=20,
                      min_q_mvar=-100, max_q_mvar=100)
        pp.create_load(self.net, self.bus, p_mw=30, q_mvar=0)
        self.net.powerfactory_slack_limits = {
            "source": "Grid/External grid", "bus_index": self.bus, "ext_grid_index": 0,
            "vm_set_pu": 1.0, "min_q_mvar": -10, "max_q_mvar": 10,
        }
        self.net.powerfactory_operating_point = {
            "branches": [],
            "pandapower_options": {
                "enforce_p_lims": True, "enforce_q_lims": True, "run_control": False, "numba": False,
            },
        }

    def test_upper_and_lower_limits_use_configured_bounds(self):
        for load_q, bound, side in ((20, 10, "upper"), (-20, -10, "lower")):
            with self.subTest(side=side):
                self.net.load.at[0, "q_mvar"] = load_q
                self.net.res_ext_grid.loc[0, "pf_q"] = 999
                solved = limits.solve_with_limits(self.net)
                self.assertAlmostEqual(solved.res_ext_grid.at[0, "q_mvar"], bound, places=5)
                self.assertEqual(solved.powerfactory_slack_result["binding_limit"], side)
                self.assertLess((solved.res_bus.at[self.bus, "vm_pu"] - 1) * bound, 0)
                self.assertEqual(solved.res_gen.at[0, "p_mw"], 20)
                self.assertEqual(solved.gen.at[0, "p_mw"], 10)
                self.assertAlmostEqual(solved.res_ext_grid.at[0, "p_mw"], 10, delta=0.1)
                self.assertEqual(solved.ext_grid.at[0, "vm_pu"], 1)
                self.assertFalse(self.net.converged)

    def test_unbound_and_disabled_limits_hold_nominal_voltage(self):
        unbound = limits.solve_with_limits(self.net)
        self.assertIsNone(unbound.powerfactory_slack_result["binding_limit"])
        self.assertAlmostEqual(unbound.res_bus.at[self.bus, "vm_pu"], 1)

        self.net.load.at[0, "q_mvar"] = 20
        self.net.powerfactory_operating_point["pandapower_options"].update(
            enforce_q_lims=False, enforce_p_lims=False,
        )
        disabled = limits.solve_with_limits(self.net)
        self.assertIsNone(disabled.powerfactory_slack_result["binding_limit"])
        self.assertAlmostEqual(disabled.res_bus.at[self.bus, "vm_pu"], 1)
        self.assertGreater(disabled.res_ext_grid.at[0, "q_mvar"], 10)
        self.assertEqual(disabled.res_gen.at[0, "p_mw"], 10)

    def test_solver_failure_includes_source_and_trial_voltage(self):
        with patch.object(limits, "solve_export", side_effect=LoadflowNotConverged):
            with self.assertRaisesRegex(RuntimeError, "External grid.*slack voltage 1 pu"):
                limits.solve_with_limits(self.net)
        self.assertFalse(self.net.converged)

    def test_unreachable_bound_fails_without_changing_input(self):
        self.net.gen.at[0, "in_service"] = False
        self.net.load.at[0, "q_mvar"] = 20
        with self.assertRaisesRegex(RuntimeError, "could not bracket the upper Q bound"):
            limits.solve_with_limits(self.net)
        self.assertEqual(self.net.ext_grid.at[0, "vm_pu"], 1)

    def test_json_round_trip_and_resolve_after_limit_releases(self):
        self.net.load.at[0, "q_mvar"] = 20
        reloaded = pp.from_json_string(pp.to_json(self.net))
        solved = limits.solve_with_limits(reloaded)
        self.assertEqual(solved.powerfactory_slack_result["binding_limit"], "upper")
        reloaded_solved = pp.from_json_string(pp.to_json(solved))
        reloaded_solved.load.at[0, "q_mvar"] = 0
        solved_again = limits.solve_with_limits(reloaded_solved)
        self.assertIsNone(solved_again.powerfactory_slack_result["binding_limit"])
        self.assertAlmostEqual(solved_again.res_bus.at[self.bus, "vm_pu"], 1)

    def test_comparison_aligns_angles_at_the_slack_and_wraps_degrees(self):
        solved = limits.solve_with_limits(self.net)
        self.net.res_bus["pf_va_degree"] = solved.res_bus.va_degree + 6
        self.net.res_bus.at[1, "pf_va_degree"] += 360
        report = compare_operating_point(self.net, solved, angle_reference_bus=self.bus).set_index("metric")
        self.assertEqual(report.at["bus.va_degree", "matched"], 2)
        self.assertAlmostEqual(report.at["bus.va_degree", "max_abs_difference"], 0)

    def capture(self, **overrides):
        app = Mock()
        app.IsAttributeModeInternal.return_value = 0
        app.GetActiveProject.return_value.GetFullName.return_value = "Project"
        app.GetActiveStudyCase.return_value.GetFullName.return_value = "Case"
        app.GetActiveScenario.return_value = None
        app.GetCalcRelevantObjects.return_value = []
        app.GetActiveNetworkVariations.return_value = []
        settings = {"iopt_net": 0, "iopt_lim": 1, "iopt_plim": 1, "iopt_at": 0, "iopt_apdist": 0}
        load_flow = Mock()
        load_flow.HasAttribute.side_effect = settings.__contains__
        load_flow.GetAttribute.side_effect = settings.__getitem__
        load_flow.GetFullName.return_value = "Project/Case/Load flow"

        source = Mock(outserv=0, loc_name="External grid")
        source.GetFullName.return_value = "Grid/External grid"
        values = {"bustp": "SL", "cQ_min": -10000, "cQ_max": 10000, **overrides}
        source.HasAttribute.side_effect = values.__contains__
        source.GetAttribute.side_effect = values.__getitem__
        source.GetAttributeUnit.return_value = "kvar"
        network = {"ElmXnet": [source], "ElmLne": [], "ElmTr2": [], "ElmTr3": []}
        with (patch.object(limit_capture.importer, "bus_dict", {source.GetNode(0): self.bus}, create=True),
              patch.object(limit_capture.importer, "line_dict", {}, create=True),
              patch.object(limit_capture.importer, "trafo_dict", {}, create=True),
              patch.object(limit_capture.importer, "trafo3w_dict", {}, create=True)):
            try:
                return limit_capture.capture_limit_model(app, network, self.net, load_flow, 0)
            finally:
                self.assertEqual(app.SetAttributeModeInternal.call_args_list, [call(1), call(0)])

    def test_capture_reads_q_bounds_with_units_and_sets_solver_options(self):
        model = self.capture()
        bounds = model.powerfactory_slack_limits
        self.assertEqual((bounds["min_q_mvar"], bounds["max_q_mvar"]), (-10, 10))
        self.assertEqual(bounds["source_values"]["cQ_max"], {"value": 10000, "unit": "kvar"})
        self.assertEqual(model.powerfactory_operating_point["pandapower_options"],
                         {"run_control": False, "enforce_q_lims": True, "enforce_p_lims": True})
        self.assertEqual(model.powerfactory_operating_point["control_limitations"], [])

    def test_capture_reports_unsupported_or_invalid_limits(self):
        for values, message in (
            ({"pQlimType": object()}, "capability curve"),
            ({"cQ_max": None}, "unsupported cQ_max"),
            ({"c:Qmax": 5000}, "effective and configured max_q_mvar differ"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.capture(**values)


if __name__ == "__main__":
    unittest.main()
