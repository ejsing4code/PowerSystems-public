"""Solve exported pandapower networks without PowerFactory data capture."""

from copy import deepcopy
from math import isfinite

import networkx as nx
import pandapower as pp
from pandapower.auxiliary import ControllerNotConverged, LoadflowNotConverged
from scipy.optimize import brentq

from voltage_droop import initialize_droop, verify_droop


Q_TOLERANCE_MVAR = 1e-3
VOLTAGE_STEP_PU = 0.01
MAX_VOLTAGE_STEPS = 20


def single_slack_index(net):
    grids = net.ext_grid.index[net.ext_grid.in_service]
    generator_slacks = net.gen.in_service & net.gen.slack
    if len(grids) != 1 or generator_slacks.any():
        raise ValueError("The limit-aware solve requires one active external grid and no generator slack")
    return int(grids[0])


def fused_bus_groups(net):
    graph = nx.Graph()
    graph.add_nodes_from(net.bus.index[net.bus.in_service])
    switches = net.switch
    fused = switches[switches.closed & (switches.et == "b") & (switches.z_ohm <= 0)]
    graph.add_edges_from(
        (row.bus, row.element) for row in fused.itertuples()
        if row.bus in graph and row.element in graph
    )
    return nx.connected_components(graph)


def solve_export(net):
    """Run the in-place load flow for an exported operating point or outage."""
    droop = net.get("powerfactory_voltage_droop")
    options = {"algorithm": "nr", "calculate_voltage_angles": True}
    context = net.get("powerfactory_operating_point")
    if context:
        options.update(context["pandapower_options"])
    if droop:
        options.update(droop["runpp_options"])
        active_voltage_buses = list(net.gen.loc[net.gen.in_service, "bus"]) + list(
            net.ext_grid.loc[net.ext_grid.in_service, "bus"]
        )
        active_droop = {
            machine["bus_index"]: machine["source_machine"] for machine in droop["machines"]
            if net.gen.at[machine["gen_index"], "in_service"]
        }
        for buses in fused_bus_groups(net):
            droop_buses = buses.intersection(active_droop)
            if droop_buses and sum(bus in buses for bus in active_voltage_buses) > 1:
                names = ", ".join(active_droop[bus] for bus in sorted(droop_buses))
                raise ValueError(f"{names}: voltage droop shares an electrical bus with another active voltage source")
        # The native controller can otherwise accept a stale voltage target after an outage.
        pp.runpp(net, **(options | {"run_control": False}))
        initialize_droop(net, droop["machines"])
    pp.runpp(net, **options)
    if droop:
        verify_droop(net, droop["machines"], options["enforce_q_lims"])


def solve_with_limits(model):
    """Solve a captured model on a copy, retaining the nominal setpoint for future solves."""
    limits = model["powerfactory_slack_limits"]
    options = model["powerfactory_operating_point"]["pandapower_options"]
    index = single_slack_index(model)
    source = limits["source"]
    if index != limits["ext_grid_index"] or model.ext_grid.at[index, "bus"] != limits["bus_index"]:
        raise ValueError(f"{source}: the active external grid no longer matches the captured slack")
    target = limits["vm_set_pu"]
    if not isfinite(target) or target <= 0:
        raise ValueError(f"{source}: invalid nominal slack voltage {target!r}")
    qmin = limits.get("min_q_mvar", float("nan"))
    qmax = limits.get("max_q_mvar", float("nan"))
    if options["enforce_q_lims"] and not (isfinite(qmin) and isfinite(qmax) and qmin <= qmax):
        raise ValueError(f"{source}: expected finite, ordered external-grid Q bounds")

    def solve_at(voltage):
        trial = deepcopy(model)
        trial.ext_grid.at[index, "vm_pu"] = voltage
        try:
            solve_export(trial)
        except (LoadflowNotConverged, ControllerNotConverged) as error:
            raise RuntimeError(f"{source}: load flow failed at slack voltage {voltage:.6g} pu") from error
        q = trial.res_ext_grid.at[index, "q_mvar"]
        if not trial.converged or not isfinite(q):
            raise RuntimeError(f"{source}: no converged external-grid Q at slack voltage {voltage:.6g} pu")
        return trial, float(q)

    solved, nominal_q = solve_at(target)
    bound = None
    if options["enforce_q_lims"]:
        if nominal_q > qmax + Q_TOLERANCE_MVAR:
            bound = ("upper", qmax, -1)
        elif nominal_q < qmin - Q_TOLERANCE_MVAR:
            bound = ("lower", qmin, 1)

    q = nominal_q
    if bound is not None:
        side, q_limit, direction = bound

        def mismatch(voltage):
            return solve_at(voltage)[1] - q_limit

        bracket = None
        previous_voltage = target
        for step in range(1, MAX_VOLTAGE_STEPS + 1):
            voltage = target + direction * step * VOLTAGE_STEP_PU
            if voltage <= 0:
                break
            if direction * mismatch(voltage) >= 0:
                bracket = sorted((previous_voltage, voltage))
                break
            previous_voltage = voltage
        if bracket is None:
            raise RuntimeError(f"{source}: could not bracket the {side} Q bound {q_limit:.6g} Mvar")
        voltage = brentq(mismatch, *bracket, xtol=1e-11)
        solved, q = solve_at(voltage)
        if abs(q - q_limit) > Q_TOLERANCE_MVAR:
            raise RuntimeError(f"{source}: solved Q {q:.6g} Mvar misses the {side} bound {q_limit:.6g} Mvar")

    solved.ext_grid.at[index, "vm_pu"] = target
    solved["powerfactory_slack_result"] = {
        "binding_limit": bound[0] if bound is not None else None,
        "q_at_nominal_voltage_mvar": nominal_q,
        "q_mvar": q,
        "vm_pu": float(solved.res_bus.at[limits["bus_index"], "vm_pu"]),
    }
    return solved
