"""PowerFactory reference data and base-case comparisons for the Estonia notebooks."""

from math import isfinite

import pandas as pd
from pandapower.control import ContinuousTapControl, DiscreteTapControl
from pandapower.converter.powerfactory import pp_import_functions as importer


RESULT_COLUMNS = {
    "bus": (("vm_pu", "pf_vm_pu", "pu"), ("va_degree", "pf_va_degree", "deg")),
    **{table: (("p_mw", "pf_p", "MW"), ("q_mvar", "pf_q", "Mvar"))
       for table in ("load", "gen", "sgen", "ext_grid")},
    **{table: (("loading_percent", "pf_loading", "percentage points"),)
       for table in ("line", "trafo", "trafo3w")},
}


def source_value(obj, attribute):
    return obj.GetAttribute(attribute) if obj.HasAttribute(attribute) else None


def branch_loss(obj, attribute, unit):
    value = source_value(obj, attribute)
    if value is None:
        return None
    source_unit = obj.GetAttributeUnit(attribute)
    scale = {unit: 1, f"k{unit[1:]}": 0.001}.get(source_unit)
    return float(value) * scale if scale is not None and isfinite(value) else None


def branch_references(network, net):
    for table, source_class, mapping in (
        ("line", "ElmLne", importer.line_dict),
        ("trafo", "ElmTr2", importer.trafo_dict),
        ("trafo3w", "ElmTr3", importer.trafo3w_dict),
    ):
        for obj in network[source_class]:
            index = mapping.get(obj)
            if table == "line":
                # AC and DC line tables can share row numbers.
                rows = index if index is not None and net.line_dc.empty else []
            else:
                rows = [index] if index is not None else []
            solved = bool(obj.HasResults(0))
            has_tap = table == "trafo" and obj.typ_id is not None and obj.typ_id.itapch
            yield {
                "table": table,
                "source": obj.GetFullName(),
                "rows": [int(row) for row in rows],
                "active": not bool(obj.outserv),
                "pl_mw": branch_loss(obj, "c:Ploss", "MW") if solved else None,
                "ql_mvar": branch_loss(obj, "c:Qloss", "Mvar") if solved else None,
                "tap_pos": source_value(obj, "c:nntap") if solved and has_tap else None,
            }


def capture_operating_point(app, network, net, load_flow, status, *, enforce_active_limits=False):
    settings = {
        key: source_value(load_flow, key)
        for key in ("iopt_net", "iopt_pq", "iopt_at", "iopt_lim", "iopt_plim", "iopt_apdist",
                    "iopt_tem", "scLoadFac", "scGenFac", "scMotFac")
    }
    if settings["iopt_lim"] not in (0, 1):
        raise ValueError(f"Unsupported reactive-limit option iopt_lim={settings['iopt_lim']!r}")
    if enforce_active_limits and settings["iopt_plim"] not in (0, 1):
        raise ValueError(f"Unsupported active-power-limit option iopt_plim={settings['iopt_plim']!r}")
    if settings["iopt_at"] == 0:
        for index, controller in net.controller.object.items():
            if isinstance(controller, (ContinuousTapControl, DiscreteTapControl)):
                net.controller.at[index, "in_service"] = False

    scenario = app.GetActiveScenario()
    limitations = []
    if settings["iopt_plim"] and not enforce_active_limits:
        limitations.append("Source active-power limits are enabled. The pandapower solve does not enforce them.")
    if settings["iopt_apdist"]:
        limitations.append("Source active-power distribution is enabled. The pandapower solve uses its exported slack settings.")
    if settings["iopt_at"] and not any(
        isinstance(controller, (ContinuousTapControl, DiscreteTapControl))
        for controller in net.controller.loc[net.controller.in_service, "object"]
    ):
        limitations.append("Source automatic tap adjustment is enabled. No active tap controller was exported.")
    options = {
        "run_control": bool(net.controller.in_service.any()),
        "enforce_q_lims": bool(settings["iopt_lim"]),
    }
    if enforce_active_limits:
        options["enforce_p_lims"] = bool(settings["iopt_plim"])
    return {
        "project": app.GetActiveProject().GetFullName(),
        "study_case": app.GetActiveStudyCase().GetFullName(),
        "scenario": scenario.GetFullName() if scenario is not None else None,
        "grids": sorted(obj.GetFullName() for obj in (app.GetCalcRelevantObjects("*.ElmNet", 0) or [])),
        "variations": sorted(obj.GetFullName() for obj in (app.GetActiveNetworkVariations() or [])),
        "load_flow": load_flow.GetFullName(),
        "load_flow_status": status,
        "powerfactory_settings": settings,
        "control_limitations": limitations,
        "pandapower_options": options,
        "active_pandapower_controllers": [
            type(controller).__name__ for controller in net.controller.loc[net.controller.in_service, "object"]
        ],
        "branches": list(branch_references(network, net)),
        "generators": [
            {
                "source": obj.GetFullName(),
                "active": not bool(obj.outserv),
                "mode": source_value(obj, "av_mode"),
                "parallel_units": source_value(obj, "ngnum"),
                "is_motor": source_value(obj, "i_mot"),
            }
            for cls in ("ElmSym", "ElmGenstat", "ElmPvsys")
            for obj in network.get(cls, [])
        ],
        "station_controllers": [
            {"source": obj.GetFullName(), "mode": source_value(obj, "i_ctrl")}
            for obj in network.get("ElmStactrl", []) if not obj.outserv
        ],
    }


def comparison_row(metric, unit, solved, reference):
    solved = pd.to_numeric(solved, errors="coerce").astype(float)
    reference = pd.to_numeric(reference, errors="coerce").astype(float)
    diff = (solved - reference).abs()
    matched = diff.map(isfinite)
    return {
        "metric": metric, "unit": unit, "matched": int(matched.sum()), "rows": len(diff),
        "max_abs_difference": diff[matched].max(),
        "missing_or_unmatched": diff.index[~matched].tolist(),
    }


def compare_operating_point(original, solved, *, angle_reference_bus=None):
    """Compare converted rows and branches, optionally using a common bus angle reference."""
    rows = []
    for table, columns in RESULT_COLUMNS.items():
        indices = original[table].index
        if indices.empty:
            continue
        reference = original[f"res_{table}"].reindex(indices)
        result = solved[f"res_{table}"].reindex(indices)
        missing = pd.Series(float("nan"), index=indices)
        for value, pf_value, unit in columns:
            actual = result.get(value, missing)
            expected = reference.get(pf_value, missing)
            if value == "va_degree" and angle_reference_bus is not None:
                actual = pd.to_numeric(actual, errors="coerce")
                expected = pd.to_numeric(expected, errors="coerce")
                actual = actual - actual.get(angle_reference_bus, float("nan"))
                expected = expected - expected.get(angle_reference_bus, float("nan"))
                actual = expected + ((actual - expected + 180) % 360 - 180)
            rows.append(comparison_row(f"{table}.{value}", unit, actual, expected))

    branches = original.powerfactory_operating_point["branches"]
    for table in ("line", "trafo", "trafo3w"):
        sources = [branch for branch in branches if branch["table"] == table and branch["active"]]
        result = solved[f"res_{table}"]
        metrics = [("pl_mw", "MW", result), ("ql_mvar", "Mvar", result)]
        if table == "trafo":
            metrics.append(("tap_pos", "steps", solved.trafo.loc[solved.trafo.tap_pos.notna()]))
        for name, unit, frame in metrics:
            relevant = sources
            if name == "tap_pos":
                relevant = [branch for branch in sources if branch[name] is not None
                            or any(index in frame.index for index in branch["rows"])]
            if not relevant:
                continue
            reference = pd.Series({branch["source"]: branch[name] for branch in relevant}, dtype=float)
            values = pd.Series({
                branch["source"]: frame[name].reindex(branch["rows"]).sum(min_count=len(branch["rows"]))
                if branch["rows"] and name in frame else float("nan") for branch in relevant
            })
            rows.append(comparison_row(f"{table}.{name}", unit, values, reference))
    return pd.DataFrame(rows)
