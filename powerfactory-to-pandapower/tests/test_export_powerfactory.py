import sys
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pandapower as pp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import export_powerfactory as export
from operating_point import capture_operating_point, compare_operating_point


class EstoniaExportTests(unittest.TestCase):
    def setUp(self):
        self.net = pp.create_empty_network()
        slack = pp.create_bus(self.net, 110)
        self.bus = pp.create_bus(self.net, 110)
        pp.create_ext_grid(self.net, slack, vm_pu=0.90)
        pp.create_line_from_parameters(self.net, slack, self.bus, 1, 0.1, 0.4, 0, 1)
        pp.set_user_pf_options(self.net, voltage_depend_loads=True)
        self.terms = dict(export.SOURCE_TERMS, kpu0=0, kpu1=1, kqu0=0, kqu1=1)
        load_type = SimpleNamespace(
            loc_name="Lod-1", GetAttribute=self.terms.__getitem__, GetFullName=lambda: "Types/Lod-1"
        )
        self.load = SimpleNamespace(
            loc_name="Example", typ_id=load_type, i_sym=0, outserv=0, scale0=1, desc=[],
            GetClassName=lambda: "ElmLod", GetFullName=lambda: "Grid/Example",
            GetAttribute={"plini": 10, "qlini": 5}.__getitem__,
            GetAttributeUnit=lambda name: "MW", HasResults=lambda *args: False,
            HasAttribute=lambda name: False,
        )

    def convert(self):
        def from_pf(network, pv_as_slack):
            export.importer.create_pp_load(self.net, self.load, "plini", network, False)
            return self.net

        with (
            patch.object(export.importer, "from_pf", from_pf),
            patch.object(export.importer, "get_connection_nodes", return_value=(self.bus, "bus")),
            patch.object(export.importer, "monopolar_in_service", return_value=True),
        ):
            return export.convert_network({"global_parameters": {"global_load_scaling": 1}})

    def test_real_load_converter_and_json_round_trip(self):
        net = pp.from_json_string(pp.to_json(self.convert()))
        self.assertEqual(net.load.loc[0, export.ZIP_COLUMNS].tolist(), [40, 60, 20, 80])
        self.assertEqual(net.estonia_load_model["loads"][0]["source_terms"], self.terms)
        pp.runpp(net, numba=False)
        voltage = net.res_bus.at[self.bus, "vm_pu"]
        self.assertAlmostEqual(net.res_load.at[0, "p_mw"], 10 * (0.4 * voltage + 0.6 * voltage**2))
        self.assertAlmostEqual(net.res_load.at[0, "q_mvar"], 5 * (0.2 * voltage + 0.8 * voltage**2))
        self.assertAlmostEqual(net.res_load.at[0, "p_mw"], -net.res_line.at[0, "p_to_mw"], places=6)

    def test_notebook_converter_options_are_forwarded(self):
        network = {"global_parameters": {"global_load_scaling": 1}}
        options = dict(
            pv_as_slack=True, pf_variable_p_loads="plini", pf_variable_p_gen="pgini",
            flag_graphics="no geodata", tap_opt="nntap", export_controller=True,
            handle_us="Nothing", max_iter=30, is_unbalanced=False, create_sections=True,
        )

        def from_pf(data, **kwargs):
            export.importer.create_pp_load(self.net, self.load, kwargs["pf_variable_p_loads"], data, False)
            return self.net

        with (
            patch.object(export.importer, "from_pf", side_effect=from_pf) as convert,
            patch.object(export.importer, "get_connection_nodes", return_value=(self.bus, "bus")),
            patch.object(export.importer, "monopolar_in_service", return_value=True),
        ):
            net = export.convert_network(network, load_flow=object(), **options)

        convert.assert_called_once_with(network, **options)
        self.assertEqual(net.load.loc[0, export.ZIP_COLUMNS].tolist(), [40, 60, 20, 80])

    def test_unknown_lod1_variant_fails_and_restores_importer(self):
        self.terms["kqu"] = 1.7
        original = export.importer.create_pp_load
        with self.assertRaisesRegex(ValueError, "Unexpected Lod-1"):
            self.convert()
        self.assertIs(export.importer.create_pp_load, original)

    def test_powerfactory_single_precision_exponents_are_accepted_and_preserved(self):
        self.terms.update(kpu=1.600000023841858, kqu=1.7999999523162842)
        net = self.convert()
        self.assertEqual(net.estonia_load_model["loads"][0]["source_terms"], self.terms)
        self.assertEqual(net.load.loc[0, export.ZIP_COLUMNS].tolist(), [40, 60, 20, 80])

    def test_mixed_zip_across_fused_switch_fails(self):
        net = self.convert()
        other = pp.create_bus(net, 110)
        pp.create_load(net, other, 2, 1)
        switch = pp.create_switch(net, self.bus, other, et="b", closed=True)
        with self.assertRaisesRegex(ValueError, "Mixed ZIP"):
            export.check_shared_buses(net)
        net.switch.at[switch, "closed"] = False
        export.check_shared_buses(net)

    def test_fold_load_scaling_preserves_zip_power_flow_and_source_values(self):
        net = self.convert()
        net.load.at[0, "scaling"] = 0.33333
        pp.runpp(net, numba=False)
        before = net.res_load.loc[0, ["p_mw", "q_mvar"]].copy()
        export.fold_load_scaling(net)
        export.fold_load_scaling(net)
        net = pp.from_json_string(pp.to_json(net))
        pp.runpp(net, numba=False)
        self.assertEqual(net.load.at[0, "scaling"], 1.0)
        self.assertEqual(net.powerfactory_folded_load_scaling[0]["scaling"], 0.33333)
        for column in before.index:
            self.assertAlmostEqual(net.res_load.at[0, column], before[column])


class VoltageDroopTests(unittest.TestCase):
    @staticmethod
    def pf_values(**attributes):
        return SimpleNamespace(
            GetAttribute=lambda name: attributes[name][0],
            GetAttributeUnit=lambda name: attributes[name][1],
        )

    def setUp(self):
        self.net = pp.create_empty_network()
        self.slack = pp.create_bus(self.net, 110)
        self.bus = pp.create_bus(self.net, 110)
        pp.create_ext_grid(self.net, self.slack)
        pp.create_line_from_parameters(self.net, self.slack, self.bus, 10, 0.1, 0.4, 0, 1)
        pp.create_load(self.net, self.bus, 30, 15)
        self.source = self.pf_values(**{
            "usetp": (1.0, "p.u."), "ddroop": (5, "%"), "ngnum": (2, " "),
            "qgini": (5000, "kvar"), "m:u:bus1": (1.005, "p.u."), "m:P:bus1": (20, "MW"),
            "m:Q:bus1": (0, "Mvar"), "usp_min": (0.9, "p.u."), "usp_max": (1.1, "p.u."),
            "cQ_min": (-30, "Mvar"), "cQ_max": (30, "Mvar"),
            "c:Qmin": (-30, "Mvar"), "c:Qmax": (30, "Mvar"),
        })
        self.source.__dict__.update(
            loc_name="Droop unit", GetFullName=lambda: "Grid/Droop unit.ElmSym", av_mode="vdroop",
            c_pstac=None, ip_ctrl=0, i_mot=0, HasAttribute=lambda name: False, HasResults=lambda i: True,
            typ_id=self.pf_values(sgn=(50000, "kVA")),
            bus1=SimpleNamespace(cterm=self.pf_values(uknom=(110, "kV"))), pQlimType=None,
        )
        self.source.bus1.cterm.GetFullName = lambda: "Grid/Bus.ElmTerm"

    def attach(self, enforce=False, active=True):
        def build(view):
            self.assertEqual(view.av_mode, "constv")
            pp.create_gen(self.net, self.bus, p_mw=20, vm_pu=view.usetp, min_q_mvar=-40, max_q_mvar=40,
                          in_service=active)

        machine = export.add_generator(self.net, self.source, build, enforce)
        self.net["powerfactory_voltage_droop"] = {
            "machines": [machine], "runpp_options": {"run_control": True, "enforce_q_lims": enforce},
        }
        return machine

    def test_aggregate_gain_and_reactive_response_after_json_and_perturbation(self):
        machine = self.attach()
        self.assertEqual(machine["gain_mvar_per_pu"], 2000)
        self.assertEqual(machine["q_set_mvar"], 10)
        self.assertEqual(machine["source_values"]["qgini"], {"value": 5000, "unit": "kvar"})
        self.assertEqual(self.source.av_mode, "vdroop")
        net = pp.from_json_string(pp.to_json(self.net))
        parallel_line = pp.create_line_from_parameters(net, self.slack, self.bus, 10, 0.1, 0.4, 0, 1)
        export.solve_export(net)
        before_q = net.res_gen.at[0, "q_mvar"]
        before_v = net.res_bus.at[self.bus, "vm_pu"]
        net.line.at[parallel_line, "in_service"] = False
        export.solve_export(net)
        self.assertGreater(net.res_gen.at[0, "q_mvar"], before_q)
        self.assertLess(net.res_bus.at[self.bus, "vm_pu"], before_v)

    def test_reactive_limit_and_outage(self):
        self.attach(enforce=True)
        self.assertEqual(self.net.gen.at[0, "max_q_mvar"], 30)
        self.net.load.at[0, "q_mvar"] = 60
        export.solve_export(self.net)
        self.assertAlmostEqual(self.net.res_gen.at[0, "q_mvar"], 30)
        self.net.gen.at[0, "in_service"] = False
        export.solve_export(self.net)
        self.assertEqual(self.net.res_gen.at[0, "q_mvar"], 0)
        self.assertFalse(self.net.controller.in_service.any())

    def test_voltage_base_changes_setpoint_and_gain(self):
        self.net.bus.at[self.bus, "vn_kv"] = 220
        machine = self.attach()
        self.assertEqual(machine["v_set_pu"], 0.5)
        self.assertEqual(machine["gain_mvar_per_pu"], 4000)
        self.assertAlmostEqual(self.net.gen.at[0, "vm_pu"], 0.5025)

    def test_unrepresentable_voltage_clamp_fails(self):
        get_attr = self.source.GetAttribute
        self.source.GetAttribute = lambda name: 1.0 if name == "usp_min" else get_attr(name)
        with self.assertRaisesRegex(ValueError, "voltage bounds can bind"):
            self.attach(enforce=True)

    def test_initially_out_of_service_machine(self):
        self.source.HasResults = lambda i: False
        self.attach(active=False)
        export.solve_export(self.net)
        self.assertFalse(self.net.controller.in_service.any())

    def test_droop_inconsistent_with_source_solution_fails(self):
        get_attr = self.source.GetAttribute
        self.source.GetAttribute = lambda name: 10 if name == "m:Q:bus1" else get_attr(name)
        with self.assertRaisesRegex(ValueError, "PowerFactory solved 10 Mvar"):
            self.attach()

    def test_droop_sharing_a_fused_bus_with_another_voltage_source_fails(self):
        self.attach()
        pp.create_switch(self.net, self.bus, self.slack, et="b", closed=True)
        with self.assertRaisesRegex(ValueError, "shares an electrical bus"):
            export.solve_export(self.net)


class ExportTargetTests(unittest.TestCase):
    @staticmethod
    def pf_object(name, path):
        obj = Mock(loc_name=name)
        obj.GetFullName.return_value = path
        return obj

    def setUp(self):
        self.project = self.pf_object("Estonia(20)", "User/Estonia(20).IntPrj")
        self.case = self.pf_object("High load case", "Study Cases/Winter/High load case.IntCase")
        self.default = self.pf_object("Base", "Scenarios/Base.IntScenario")
        self.scenario = self.pf_object("Winter peak", "Scenarios/Winter/Winter peak.IntScenario")
        self.ldf = Mock()
        self.ldf.Execute.return_value = 0
        self.case.GetContents.return_value = [self.ldf]
        self.study_folder = Mock()
        self.study_folder.GetContents.return_value = [self.case]
        self.scenario_folder = Mock()
        self.scenario_folder.GetContents.return_value = [self.default, self.scenario]

        self.app = Mock()
        self.app.ActivateProject.return_value = 0
        self.app.GetActiveProject.return_value = self.project
        self.app.GetActiveStudyCase.return_value = None
        self.app.GetActiveScenario.return_value = None
        self.app.GetProjectFolder.side_effect = {"study": self.study_folder, "scen": self.scenario_folder}.__getitem__
        self.app.IsAttributeModeInternal.return_value = 0
        self.project.Deactivate.side_effect = lambda: self.set_active("GetActiveProject", None)
        self.case.Activate.side_effect = self.activate_case
        for scenario in (self.default, self.scenario):
            scenario.Activate.side_effect = lambda obj=scenario: self.set_active("GetActiveScenario", obj)
            scenario.Deactivate.side_effect = lambda _mode: self.set_active("GetActiveScenario", None)

        self.net = pp.create_empty_network()
        self.net["estonia_load_model"] = {}
        pp.set_user_pf_options(self.net, voltage_depend_loads=True)
        self.extract = self.enterContext(patch.object(export, "create_network_dict"))
        self.convert = self.enterContext(patch.object(export, "convert_network", return_value=self.net))

    def set_active(self, getter, value):
        getattr(self.app, getter).return_value = value
        return 0

    def activate_case(self):
        self.set_active("GetActiveStudyCase", self.case)
        return self.set_active("GetActiveScenario", self.default)

    def read_case(self, scenario_name="Winter peak"):
        return export.read_case(self.app, "Estonia(20)", "High load case", scenario_name)

    def test_named_scenario_exports_selected_state_and_restores_case_default(self):
        def extract(app):
            self.assertIs(app.GetActiveStudyCase(), self.case)
            self.assertIs(app.GetActiveScenario(), self.scenario)
            self.ldf.Execute.assert_called_once_with()

        self.extract.side_effect = extract
        net = pp.from_json_string(pp.to_json(self.read_case()))
        self.assertEqual(net.estonia_load_model, {
            "project": "Estonia(20)", "study_case": "High load case",
            "scenario": "Winter peak", "voltage_dependency": True,
        })
        self.assertTrue(net.pf_converged)
        self.study_folder.GetContents.assert_called_once_with("*.IntCase", 1)
        self.scenario_folder.GetContents.assert_called_once_with("*.IntScenario", 1)
        self.default.Activate.assert_called_once_with()
        self.project.Deactivate.assert_called_once_with()
        self.assertEqual(self.app.SetAttributeModeInternal.call_args_list, [call(1), call(0)])

    def test_notebook_captures_context_before_restoring_the_scenario(self):
        self.ldf.iopt_net = 0

        def capture(app, network, net, load_flow, status):
            self.assertIs(app.GetActiveScenario(), self.scenario)
            self.assertIs(network, self.extract.return_value)
            self.assertIs(net, self.net)
            self.assertIs(load_flow, self.ldf)
            self.assertEqual(status, 0)
            return {"scenario": self.scenario.GetFullName()}

        with patch("operating_point.capture_operating_point", side_effect=capture) as snapshot:
            net = export.read_case(self.app, "Estonia(20)", "High load case", "Winter peak",
                                   capture_context=True)
        snapshot.assert_called_once()
        self.assertEqual(net.powerfactory_operating_point["scenario"], self.scenario.GetFullName())
        self.default.Activate.assert_called_once_with()

    def test_no_scenario_clears_active_scenario_and_restores_case_default(self):
        self.extract.side_effect = lambda app: self.assertIsNone(app.GetActiveScenario())
        net = self.read_case(scenario_name=None)
        self.assertIsNone(net.estonia_load_model["scenario"])
        self.default.Deactivate.assert_called_once_with(0)
        self.default.Activate.assert_called_once_with()

    def test_missing_case_and_scenario_fail_before_activation(self):
        with self.assertRaisesRegex(ValueError, "No study case named"):
            export.read_case(self.app, "Estonia(20)", "high load case", "Winter peak")
        self.app.GetActiveProject.return_value = self.project
        with self.assertRaisesRegex(ValueError, "No operation scenario named"):
            self.read_case("winter peak")
        self.case.Activate.assert_not_called()
        self.ldf.Execute.assert_not_called()

    def test_duplicate_case_and_scenario_fail_before_load_flow(self):
        duplicate_case = self.pf_object("High load case", "Study Cases/Other/High load case.IntCase")
        self.study_folder.GetContents.return_value = [self.case, duplicate_case]
        with self.assertRaisesRegex(ValueError, "Multiple study cases.*Study Cases/Other"):
            self.read_case()
        self.app.GetActiveProject.return_value = self.project
        self.study_folder.GetContents.return_value = [self.case]
        duplicate_scenario = self.pf_object("Winter peak", "Scenarios/Other/Winter peak.IntScenario")
        self.scenario_folder.GetContents.return_value = [self.scenario, duplicate_scenario]
        with self.assertRaisesRegex(ValueError, "Multiple operation scenarios.*Scenarios/Other"):
            self.read_case()
        self.ldf.Execute.assert_not_called()

    def test_project_activation_mismatch(self):
        with self.assertRaisesRegex(ValueError, "Active project.*Estonia"):
            export.read_case(self.app, "Another project", "High load case", "Winter peak")
        self.app.GetProjectFolder.assert_not_called()

    def test_case_activation_mismatch_even_when_name_matches(self):
        wrong_case = self.pf_object("High load case", "Study Cases/Other/High load case.IntCase")
        self.case.Activate.side_effect = lambda: self.set_active("GetActiveStudyCase", wrong_case)
        with self.assertRaisesRegex(ValueError, "Active study case.*Other"):
            self.read_case()
        self.scenario.Activate.assert_not_called()

    def test_scenario_activation_mismatch(self):
        self.scenario.Activate.side_effect = None
        self.scenario.Activate.return_value = 0
        with self.assertRaisesRegex(ValueError, "Active operation scenario.*Base"):
            self.read_case()
        self.ldf.Execute.assert_not_called()

    def test_case_default_is_restored_after_failed_load_flow(self):
        self.ldf.Execute.return_value = 1
        with self.assertRaisesRegex(ValueError, "PowerFactory load flow failed"):
            self.read_case()
        self.extract.assert_not_called()
        self.default.Activate.assert_called_once_with()
        self.project.Deactivate.assert_called_once_with()

    def test_scenario_change_during_load_flow_aborts_extraction(self):
        self.ldf.Execute.side_effect = lambda: self.set_active("GetActiveScenario", None)
        with self.assertRaisesRegex(ValueError, "Active operation scenario is None"):
            self.read_case()
        self.extract.assert_not_called()
        self.default.Activate.assert_called_once_with()

    def test_cli_requires_exactly_one_scenario_flag(self):
        base_args = ["export_powerfactory.py", "--project", "Estonia(20)",
                     "--study-case", "High load case", "output.json"]
        for scenario_args in ([], ["--scenario", "Winter peak", "--no-scenario"]):
            with (self.subTest(scenario_args=scenario_args),
                  patch.object(sys, "argv", base_args + scenario_args),
                  redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error):
                export.main()
            self.assertEqual(error.exception.code, 2)

    def test_cli_writes_no_file_if_restoration_fails(self):
        self.default.Activate.side_effect = None
        self.default.Activate.return_value = 1
        with TemporaryDirectory() as folder:
            output = Path(folder) / "export.json"
            args = ["export_powerfactory.py", "--project", "Estonia(20)", "--study-case", "High load case",
                    "--no-scenario", str(output)]
            pf = SimpleNamespace(GetApplication=lambda: self.app)
            with (patch.dict(sys.modules, powerfactory=pf), patch.object(sys, "argv", args),
                  self.assertRaisesRegex(ValueError, "Cannot activate operation scenario 'Base'")):
                export.main()
            self.assertFalse(output.exists())
        self.project.Deactivate.assert_called_once_with()


class NotebookComparisonTests(unittest.TestCase):
    def test_capture_respects_disabled_tap_control_and_normalizes_branch_units(self):
        from pandapower.control import ContinuousTapControl

        net = pp.create_empty_network()
        hv_bus = pp.create_bus(net, 110)
        lv_bus = pp.create_bus(net, 20)
        trafo = pp.create_transformer(net, hv_bus, lv_bus, "25 MVA 110/20 kV")
        ContinuousTapControl(net, trafo, vm_set_pu=1)
        app = Mock()
        for method, path in (("GetActiveProject", "Project"), ("GetActiveStudyCase", "Case"),
                             ("GetActiveScenario", "Scenario")):
            getattr(app, method).return_value.GetFullName.return_value = path
        app.GetCalcRelevantObjects.return_value = []
        app.GetActiveNetworkVariations.return_value = []
        load_flow = Mock()
        settings = {"iopt_lim": 1, "iopt_at": 0, "iopt_plim": 1}
        load_flow.HasAttribute.side_effect = settings.__contains__
        load_flow.GetAttribute.side_effect = settings.__getitem__
        load_flow.GetFullName.return_value = "Case/Load flow"
        source = Mock(outserv=0, typ_id=SimpleNamespace(itapch=True))
        source.GetFullName.return_value = "Grid/Transformer"
        values = {"c:Ploss": 250, "c:nntap": 0}
        source.HasAttribute.side_effect = values.__contains__
        source.GetAttribute.side_effect = values.__getitem__
        source.GetAttributeUnit.return_value = "kW"
        network = {"ElmLne": [], "ElmTr2": [source], "ElmTr3": []}
        with (patch.object(export.importer, "line_dict", {}, create=True),
              patch.object(export.importer, "trafo_dict", {source: trafo}, create=True),
              patch.object(export.importer, "trafo3w_dict", {}, create=True)):
            context = capture_operating_point(app, network, net, load_flow, 0)
        self.assertFalse(net.controller.in_service.any())
        self.assertEqual(context["pandapower_options"], {"run_control": False, "enforce_q_lims": True})
        self.assertEqual(len(context["control_limitations"]), 1)
        self.assertEqual(context["branches"][0]["pl_mw"], 0.25)
        self.assertIsNone(context["branches"][0]["ql_mvar"])
        self.assertEqual(context["branches"][0]["tap_pos"], 0)

    def test_round_trip_comparison_identifies_missing_source_results_and_branches(self):
        net = pp.create_empty_network()
        source_bus = pp.create_bus(net, 110)
        load_bus = pp.create_bus(net, 110)
        pp.create_ext_grid(net, source_bus)
        line = pp.create_line_from_parameters(net, source_bus, load_bus, 1, 0.1, 0.4, 0, 1)
        pp.create_load(net, load_bus, 1, 0.25)
        net.res_bus.loc[source_bus, "pf_vm_pu"] = 1
        net.powerfactory_operating_point = {
            "pandapower_options": {"run_control": False, "enforce_q_lims": True},
            "branches": [
                {"source": "Line 1", "table": "line", "active": True,
                 "rows": [line], "pl_mw": 0, "ql_mvar": None},
                {"source": "Unmapped line", "table": "line", "active": True,
                 "rows": [], "pl_mw": 0, "ql_mvar": 0},
            ],
        }
        solved = pp.from_json_string(pp.to_json(net))
        export.solve_export(solved)
        report = compare_operating_point(net, solved).set_index("metric")
        self.assertEqual(report.at["bus.vm_pu", "matched"], 1)
        self.assertEqual(report.at["bus.vm_pu", "missing_or_unmatched"], [load_bus])
        self.assertEqual(report.at["line.pl_mw", "matched"], 1)
        self.assertEqual(report.at["line.pl_mw", "missing_or_unmatched"], ["Unmapped line"])
        self.assertEqual(report.at["line.ql_mvar", "matched"], 0)


if __name__ == "__main__":
    unittest.main()
