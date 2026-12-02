"""Capture the PowerFactory data needed by the limit-aware load flow."""

from copy import deepcopy

from pandapower.converter.powerfactory import pp_import_functions as importer

from load_flow_solver import Q_TOLERANCE_MVAR, single_slack_index, solve_with_limits
from operating_point import capture_operating_point, source_value
from voltage_droop import measure


def capture_limit_model(app, network, net, load_flow, status):
    """Return an exportable copy with configured limits and the current PF references."""
    if status != 0 or source_value(load_flow, "iopt_net") != 0:
        raise ValueError("Limit capture requires a converged balanced AC PowerFactory load flow")
    if source_value(load_flow, "iopt_apdist") != 0:
        raise ValueError("PowerFactory active-power distribution is unsupported by the single-slack solve")

    model = deepcopy(net)
    index = single_slack_index(model)
    bus = int(model.ext_grid.at[index, "bus"])
    name = model.ext_grid.at[index, "name"]

    original_mode = app.IsAttributeModeInternal()
    try:
        app.SetAttributeModeInternal(1)
        sources = [
            item for item in network["ElmXnet"]
            if not item.outserv and item.loc_name == name
            and importer.bus_dict.get(item.GetNode(0)) == bus
        ]
        if len(sources) != 1 or source_value(sources[0], "bustp") != "SL":
            raise ValueError(f"Could not match {name!r} at bus {bus} to one active PowerFactory ElmXnet slack")
        source = sources[0]
        path = source.GetFullName()
        control_node = source_value(source, "cpCtrlNode")
        if control_node and getattr(control_node, "cterm", control_node) != source.GetNode(0):
            raise ValueError(f"{path}: remote external-grid voltage control is unsupported")

        context = capture_operating_point(app, network, model, load_flow, status, enforce_active_limits=True)
        enforce_q = context["pandapower_options"]["enforce_q_lims"]
        if enforce_q and source_value(source, "pQlimType"):
            raise ValueError(f"{path}: an external-grid P-Q capability curve is unsupported")

        bounds = {}
        raw = {}
        reactive_power = {"Mvar": 1, "kvar": 1e-3}
        for key, attribute, effective in (
            ("min_q_mvar", "cQ_min", "c:Qmin"),
            ("max_q_mvar", "cQ_max", "c:Qmax"),
        ):
            if not source.HasAttribute(attribute):
                if enforce_q:
                    raise ValueError(f"{path}: missing configured external-grid Q bound {attribute}")
                continue
            bounds[key], raw[attribute] = measure(source, attribute, reactive_power, path)
            if enforce_q and source.HasAttribute(effective):
                value, raw[effective] = measure(source, effective, reactive_power, path)
                if abs(value - bounds[key]) > Q_TOLERANCE_MVAR:
                    raise ValueError(f"{path}: effective and configured {key} differ; only fixed Q bounds are supported")

        target = float(model.ext_grid.at[index, "vm_pu"])
        model["powerfactory_operating_point"] = context
        model["powerfactory_slack_limits"] = {
            "source": path,
            "ext_grid_index": index,
            "bus_index": bus,
            "vm_set_pu": target,
            "source_values": raw,
            **bounds,
        }
        return model
    finally:
        app.SetAttributeModeInternal(original_mode)
