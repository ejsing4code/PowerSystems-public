"""Export a PowerFactory operating point to pandapower JSON."""

import argparse
from math import isclose
from pathlib import Path
from unittest.mock import patch

import pandapower as pp
from pandapower.converter.powerfactory import pp_import_functions as importer
from pandapower.converter.powerfactory.pf_export_functions import create_network_dict

from load_flow_solver import fused_bus_groups, solve_export
from voltage_droop import add_generator


SOURCE_TERMS = dict(
    aP=0, bP=0, cP=1, kpu=1.6,
    aQ=0, bQ=0, cQ=1, kqu=1.8,
)
ZIP_TERMS = dict(
    aP=0, bP=0.4, cP=0.6, kpu0=0, kpu1=1, kpu=2,
    aQ=0, bQ=0.2, cQ=0.8, kqu0=0, kqu1=1, kqu=2,
)
ZIP_COLUMNS = [
    "const_i_p_percent", "const_z_p_percent",
    "const_i_q_percent", "const_z_q_percent",
]


class ZipLoadType:
    def GetAttribute(self, name):
        return ZIP_TERMS[name]


class LoadView:
    """Present a ZIP type to the importer and forward reads to the real load."""

    typ_id = ZipLoadType()

    def __init__(self, source):
        self.source = source

    def __getattr__(self, name):
        return getattr(self.source, name)


def convert_network(network, load_flow=None, *, pv_as_slack=False, **converter_options):
    if pp.__version__ != "3.5.6":
        raise ValueError("The Estonia adapter requires pandapower 3.5.6")

    source_metadata = []
    droop_machines = []
    original = importer.create_pp_load
    original_generator = importer.create_sgen_sym

    def create_load(net, item, pf_variable_p_loads, dict_net, is_unbalanced):
        args = (pf_variable_p_loads, dict_net, is_unbalanced)
        if item.GetClassName() != "ElmLod" or item.typ_id is None:
            return original(net, item, *args)
        load_type = item.typ_id
        if load_type.loc_name != "Lod-1":
            return original(net, item, *args)
        terms = {name: load_type.GetAttribute(name) for name in ZIP_TERMS}
        # PowerFactory can return the exponents as single-precision floats.
        matches_source = all(
            isclose(terms[name], value, rel_tol=0, abs_tol=1e-7 if name in ("kpu", "kqu") else 0)
            for name, value in SOURCE_TERMS.items()
        )
        if item.i_sym or not matches_source:
            raise ValueError(f"Unexpected Lod-1 configuration on {item.loc_name}: {terms}")
        before = net.load.index
        original(net, LoadView(item), *args)
        created = net.load.index.difference(before)
        if len(created) != 1:
            raise ValueError(f"Expected one load row for {item.loc_name}, got {len(created)}")
        index = int(created[0])
        source_metadata.append({
            "load_index": index,
            "source_load": item.GetFullName(),
            "source_type": load_type.GetFullName(),
            "source_terms": terms,
            "pp_bus_base_kv": float(net.bus.at[net.load.at[index, "bus"], "vn_kv"]),
            "nominal_p_mw": float(net.load.at[index, "p_mw"]),
            "nominal_q_mvar": float(net.load.at[index, "q_mvar"]),
            "scaling": float(net.load.at[index, "scaling"]),
        })

    def create_generator(net, item, pv_as_slack, pf_variable_p_gen, dict_net, export_ctrl):
        args = (pv_as_slack, pf_variable_p_gen, dict_net, export_ctrl)
        if item.av_mode != "vdroop":
            return original_generator(net, item, *args)
        if load_flow is None or load_flow.iopt_net != 0 or load_flow.iopt_lim not in (0, 1):
            raise ValueError(f"{item.GetFullName()}: voltage droop requires a balanced AC load flow with a known reactive-limit policy")
        droop_machines.append(add_generator(
            net, item, lambda view: original_generator(net, view, *args), bool(load_flow.iopt_lim),
        ))

    with (
        patch.object(importer, "create_pp_load", create_load),
        patch.object(importer, "create_sgen_sym", create_generator),
    ):
        net = importer.from_pf(network, pv_as_slack=pv_as_slack, **converter_options)

    if droop_machines:
        net["powerfactory_voltage_droop"] = {
            "machines": droop_machines,
            "powerfactory_iopt_lim": load_flow.iopt_lim,
            "runpp_options": {"run_control": True, "enforce_q_lims": bool(load_flow.iopt_lim)},
        }
    if not source_metadata:
        raise ValueError("No Lod-1 loads were converted")
    net["estonia_load_model"] = {
        "method": "Separate P/Q ZIP fits matching value and slope at 1 pu",
        "loads": source_metadata,
    }
    if net.user_pf_options.get("voltage_depend_loads"):
        check_shared_buses(net)
    return net


def check_shared_buses(net):
    """Reject cases where the solver can average different ZIP fractions."""
    active = net.load.loc[net.load.in_service]
    for buses in fused_bus_groups(net):
        loads = active.loc[active.bus.isin(buses)]
        if len(loads[ZIP_COLUMNS].drop_duplicates()) > 1:
            raise ValueError(f"Mixed ZIP fractions on a shared electrical bus: {loads.name.tolist()}")


def find_project_object(app, folder_type, object_class, label, name):
    folder = app.GetProjectFolder(folder_type)
    objects = folder.GetContents(f"*.{object_class}", 1) if folder is not None else []
    matches = [obj for obj in objects if obj.loc_name == name]
    if not matches:
        raise ValueError(f"No {label} named {name!r} in the active project")
    if len(matches) > 1:
        paths = ", ".join(sorted(obj.GetFullName() for obj in matches))
        raise ValueError(f"Multiple {label}s named {name!r}: {paths}")
    return matches[0]


def object_path(obj):
    return obj.GetFullName() if obj is not None else None


def check_active(label, active, expected):
    actual_path = object_path(active)
    expected_path = object_path(expected)
    if actual_path != expected_path:
        raise ValueError(f"Active {label} is {actual_path!r}, expected {expected_path!r}")


def check_active_case(app, project, case):
    check_active("project", app.GetActiveProject(), project)
    check_active("study case", app.GetActiveStudyCase(), case)


def select_study_case(app, project, case):
    check_active("project", app.GetActiveProject(), project)
    if object_path(app.GetActiveStudyCase()) != object_path(case) and case.Activate() != 0:
        raise ValueError(f"Cannot activate study case {case.loc_name!r}")
    check_active_case(app, project, case)


def select_scenario(app, scenario):
    active = app.GetActiveScenario()
    if object_path(active) != object_path(scenario):
        if scenario is None:
            # The exporter uses a standalone engine session. Do not save scenario edits.
            if active.Deactivate(0) != 0:
                raise ValueError(f"Cannot deactivate operation scenario {active.loc_name!r}")
        elif scenario.Activate() != 0:
            raise ValueError(f"Cannot activate operation scenario {scenario.loc_name!r}")
    check_active("operation scenario", app.GetActiveScenario(), scenario)


def read_case(app, project_name, study_case_name, scenario_name, *, capture_context=False):
    if app.ActivateProject(project_name) != 0:
        raise ValueError(f"Cannot activate project {project_name!r}")
    project = app.GetActiveProject()
    if project is None:
        raise ValueError(f"No active project after activating {project_name!r}")
    try:
        if project.loc_name != project_name:
            raise ValueError(f"Active project is {project.loc_name!r}, expected {project_name!r}")
        case = find_project_object(app, "study", "IntCase", "study case", study_case_name)
        scenario = None
        if scenario_name is not None:
            scenario = find_project_object(app, "scen", "IntScenario", "operation scenario", scenario_name)

        select_study_case(app, project, case)
        commands = case.GetContents("*.ComLdf", 1)
        if len(commands) != 1:
            raise ValueError(f"Expected one existing load-flow command in {case.loc_name!r}")

        original_scenario = app.GetActiveScenario()
        try:
            select_scenario(app, scenario)
            check_active_case(app, project, case)
            load_flow = commands[0]
            if capture_context and load_flow.iopt_net != 0:
                raise ValueError("The Estonia notebook exporter requires a balanced AC load flow")
            status = load_flow.Execute()
            if status != 0:
                raise ValueError(f"PowerFactory load flow failed (ComLdf returned {status})")
            check_active_case(app, project, case)
            check_active("operation scenario", app.GetActiveScenario(), scenario)

            original_attribute_mode = app.IsAttributeModeInternal()
            app.SetAttributeModeInternal(1)
            try:
                network = create_network_dict(app)
                net = convert_network(network, load_flow=load_flow)
                if capture_context:
                    from operating_point import capture_operating_point

                    net["powerfactory_operating_point"] = capture_operating_point(
                        app, network, net, load_flow, status,
                    )
            except Exception as exc:
                if capture_context:
                    raise ValueError(
                        f"PowerFactory load flow converged, but conversion or reference capture failed: {exc}"
                    ) from exc
                raise
            finally:
                app.SetAttributeModeInternal(original_attribute_mode)
        finally:
            select_study_case(app, project, case)
            select_scenario(app, original_scenario)

        net["pf_converged"] = True
        net["estonia_load_model"].update(
            project=project.loc_name,
            study_case=case.loc_name,
            scenario=scenario.loc_name if scenario is not None else None,
            voltage_dependency=bool(net.user_pf_options["voltage_depend_loads"]),
        )
        return net
    finally:
        if project.Deactivate() not in (0, None) or object_path(app.GetActiveProject()) == object_path(project):
            raise ValueError(f"Cannot deactivate project {project.loc_name!r} after export")


def fold_load_scaling(net):
    """Store scaled load setpoints explicitly for consumers that read raw P/Q."""
    loads = net.load.loc[net.load.scaling != 1, ["p_mw", "q_mvar", "scaling"]]
    if loads.empty:
        return
    net["powerfactory_folded_load_scaling"] = [
        {"load_index": int(row.Index), "p_mw": row.p_mw, "q_mvar": row.q_mvar, "scaling": row.scaling}
        for row in loads.itertuples()
    ]
    columns = ["p_mw", "q_mvar"]
    net.load.loc[loads.index, columns] = loads[columns].mul(loads.scaling, axis=0)
    net.load.loc[loads.index, "scaling"] = 1.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Exact PowerFactory project name")
    parser.add_argument("--study-case", required=True, help="Exact study case name")
    scenario = parser.add_mutually_exclusive_group(required=True)
    scenario.add_argument("--scenario", help="Exact operation scenario name")
    scenario.add_argument("--no-scenario", action="store_true", help="Export without an active operation scenario")
    parser.add_argument("--fold-load-scaling", action="store_true", help="Store scaled load P/Q directly for CONDUCTOR")
    parser.add_argument("output", type=Path, help="Destination pandapower JSON file")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Output already exists: {args.output}")

    import powerfactory as pf

    app = pf.GetApplication()
    if app is None:
        raise SystemExit("Could not connect to the PowerFactory engine")
    net = read_case(app, args.project, args.study_case, args.scenario)
    if args.fold_load_scaling:
        fold_load_scaling(net)
    serialized = pp.to_json(net)
    validation_net = pp.from_json_string(serialized)
    solve_export(validation_net)
    comparisons = {
        "res_bus": {"vm_pu": "pf_vm_pu", "va_degree": "pf_va_degree"},
        "res_load": {"p_mw": "pf_p", "q_mvar": "pf_q"},
        "res_gen": {"p_mw": "pf_p", "q_mvar": "pf_q"},
        "res_sgen": {"p_mw": "pf_p", "q_mvar": "pf_q"},
        "res_ext_grid": {"p_mw": "pf_p", "q_mvar": "pf_q"},
        "res_line": {"loading_percent": "pf_loading"},
        "res_trafo": {"loading_percent": "pf_loading"},
    }
    for table, columns in comparisons.items():
        for result, reference in columns.items():
            if reference not in net[table] or result not in validation_net[table]:
                if len(net[table]):
                    print(f"{table}.{result}: missing comparison data")
                continue
            values = (validation_net[table][result] - net[table][reference]).dropna()
            if len(values):
                print(f"{table}.{result}: max absolute difference {values.abs().max():.6g} "
                      f"({len(values)}/{len(net[table])} matched rows)")
            elif len(net[table]):
                print(f"{table}.{result}: no matched results ({len(net[table])} source rows)")
    with args.output.open("x", encoding="utf-8") as output:
        output.write(serialized)
    print(f"Exported {args.output}")


if __name__ == "__main__":
    main()
