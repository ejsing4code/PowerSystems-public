"""Translate PowerFactory local synchronous-machine voltage Q-droop."""

from math import isclose, isfinite

from pandapower.control.controller.station_control import BinarySearchControl, VDroopControl_local


MODE = "V_ctrl_Q_droop_local"
VOLTAGE_TOLERANCE_PU = 1e-6


class GeneratorView:
    """Reuse the stock PV row builder with the source's solved voltage as the initial guess."""

    av_mode = "constv"

    def __init__(self, source, voltage):
        self.source = source
        self.usetp = voltage

    def __getattr__(self, name):
        return getattr(self.source, name)


def measure(obj, attribute, scales, source):
    try:
        value = obj.GetAttribute(attribute)
        unit = obj.GetAttributeUnit(attribute)
    except (AttributeError, KeyError) as error:
        raise ValueError(f"{source}: missing PowerFactory attribute {attribute}") from error
    if not isinstance(unit, str) or unit.strip() not in scales or not isinstance(value, (float, int)) or not isfinite(value):
        raise ValueError(f"{source}: unsupported {attribute} value or unit ({value!r} {unit})")
    return value * scales[unit.strip()], {"value": value, "unit": unit}


def add_generator(net, machine, build_generator, enforce_limits):
    """Build the generator and attach native pandapower controllers for its droop law."""
    source = machine.GetFullName()
    station = machine.c_pstac
    reference = machine.ip_ctrl or (machine.HasAttribute("c:iRefElement") and machine.GetAttribute("c:iRefElement"))
    if machine.i_mot or reference or (station is not None and not station.outserv):
        raise ValueError(f"{source}: voltage droop requires a local non-reference generator without an active station controller")
    if machine.typ_id is None or machine.bus1 is None or machine.bus1.cterm is None:
        raise ValueError(f"{source}: voltage droop requires a machine type and local terminal")
    if enforce_limits is None:
        raise ValueError(f"{source}: unknown PowerFactory reactive-limit policy")

    raw = {}
    per_unit = {"p.u.": 1, "pu": 1, "": 1}
    reactive_power = {"Mvar": 1, "kvar": 1e-3}
    voltage_setpoint, raw["usetp"] = measure(machine, "usetp", per_unit, source)
    droop_percent, raw["ddroop"] = measure(machine, "ddroop", {"%": 1}, source)
    base_mva, raw["TypSym.sgn"] = measure(machine.typ_id, "sgn", {"MVA": 1, "kVA": 1e-3}, source)
    units, raw["ngnum"] = measure(machine, "ngnum", {"": 1}, source)
    q_per_machine, raw["qgini"] = measure(machine, "qgini", reactive_power, source)
    _, raw["cQ_min"] = measure(machine, "cQ_min", reactive_power, source)
    _, raw["cQ_max"] = measure(machine, "cQ_max", reactive_power, source)
    vmin, raw["usp_min"] = measure(machine, "usp_min", per_unit, source)
    vmax, raw["usp_max"] = measure(machine, "usp_max", per_unit, source)
    terminal = machine.bus1.cterm
    source_bus_kv, raw["ElmTerm.uknom"] = measure(terminal, "uknom", {"kV": 1, "V": 1e-3}, source)
    if droop_percent <= 0 or base_mva <= 0 or source_bus_kv <= 0 or units < 1 or int(units) != units:
        raise ValueError(f"{source}: expected positive ddroop, rated MVA, bus voltage base and integer ngnum")

    voltage_initial = voltage_setpoint
    if machine.HasResults(0):
        voltage_initial, raw["m:u:bus1"] = measure(machine, "m:u:bus1", per_unit, source)
        _, raw["m:P:bus1"] = measure(machine, "m:P:bus1", {"MW": 1, "kW": 1e-3}, source)
        solved_q, raw["m:Q:bus1"] = measure(machine, "m:Q:bus1", reactive_power, source)

    before = net.gen.index
    build_generator(GeneratorView(machine, voltage_initial))
    created = net.gen.index.difference(before)
    if len(created) != 1:
        raise ValueError(f"{source}: expected one pandapower generator row for voltage droop")
    index = int(created[0])
    bus = int(net.gen.at[index, "bus"])
    pp_bus_kv = float(net.bus.at[bus, "vn_kv"])
    if not isfinite(pp_bus_kv) or pp_bus_kv <= 0:
        raise ValueError(f"{source}: invalid pandapower bus voltage base {pp_bus_kv!r}")
    ratio = source_bus_kv / pp_bus_kv
    voltage_setpoint *= ratio
    net.gen.at[index, "vm_pu"] = voltage_initial * ratio
    active = bool(net.gen.at[index, "in_service"])
    if active and "m:u:bus1" not in raw:
        raise ValueError(f"{source}: missing PowerFactory load-flow results for in-service droop generator")
    gain = 100 * base_mva * units / droop_percent / ratio
    q_setpoint = q_per_machine * units

    qmin = float(net.gen.at[index, "min_q_mvar"])
    qmax = float(net.gen.at[index, "max_q_mvar"])
    if enforce_limits:
        if machine.pQlimType:
            raise ValueError(f"{source}: voltage droop with a capability curve is unsupported")
        if active:
            qmin, raw["c:Qmin"] = measure(machine, "c:Qmin", reactive_power, source)
            qmax, raw["c:Qmax"] = measure(machine, "c:Qmax", reactive_power, source)
            net.gen.loc[index, ["min_q_mvar", "max_q_mvar"]] = [qmin, qmax]
        if not isfinite(qmin) or not isfinite(qmax) or qmin > qmax:
            raise ValueError(f"{source}: voltage droop requires finite ordered reactive limits")
        # The native controller does not clamp the voltage target. Verify the
        # source clamp cannot bind over the effective reactive power range.
        target_min = voltage_setpoint - (qmax - q_setpoint) / gain
        target_max = voltage_setpoint - (qmin - q_setpoint) / gain
        if not vmin * ratio <= target_min <= target_max <= vmax * ratio:
            raise ValueError(f"{source}: PowerFactory droop voltage bounds can bind and are unsupported")

    if active:
        baseline_q = q_setpoint + gain * (voltage_setpoint - voltage_initial * ratio)
        if enforce_limits:
            baseline_q = min(max(baseline_q, qmin), qmax)
        if not isclose(solved_q, baseline_q, rel_tol=0, abs_tol=max(1e-3, 2 * VOLTAGE_TOLERANCE_PU * gain)):
            raise ValueError(f"{source}: mapped droop predicts {baseline_q:.6g} Mvar at the source voltage, PowerFactory solved {solved_q:.6g} Mvar")

    # Leave the controllers registered for later re-energization of the machine.
    # The control-aware solve sets their service flags from the generator each time.
    control = BinarySearchControl(
        net, ctrl_in_service=active, output_element="gen", output_variable="vm_pu",
        output_element_index=[index], output_element_in_service=[active], output_values_distribution=[1],
        input_element="res_gen", input_variable="q_mvar", input_element_index=[index], input_inverted=[False],
        set_point=voltage_setpoint, control_modus=MODE, bus_idx=bus, tol=VOLTAGE_TOLERANCE_PU,
        in_service=active, name=machine.loc_name,
    )
    droop = VDroopControl_local(
        net, q_droop_mvar=gain, controller_idx=control.index, bus_idx=bus, control_modus=MODE,
        q_set_mvar=q_setpoint, vm_set_pu_bsc=voltage_setpoint, tol=VOLTAGE_TOLERANCE_PU,
        in_service=active, name=machine.loc_name,
    )
    return {
        "source_machine": source, "source_terminal": terminal.GetFullName(), "source_mode": machine.av_mode,
        "source_values": raw, "gen_index": index, "bus_index": bus, "pp_bus_base_kv": pp_bus_kv,
        "voltage_controller_index": int(control.index), "droop_controller_index": int(droop.index),
        "q_set_mvar": q_setpoint, "v_set_pu": voltage_setpoint, "gain_mvar_per_pu": gain,
        "min_q_mvar": qmin, "max_q_mvar": qmax,
    }


def verify_droop(net, machines, enforce_limits):
    """Check the solved Q against the droop law, including saturation when enabled."""
    for machine in machines:
        index = machine["gen_index"]
        if not net.gen.at[index, "in_service"]:
            continue
        gain = machine["gain_mvar_per_pu"]
        voltage = net.res_bus.at[machine["bus_index"], "vm_pu"]
        expected = machine["q_set_mvar"] + gain * (machine["v_set_pu"] - voltage)
        if enforce_limits:
            qmin = net.gen.at[index, "min_q_mvar"]
            qmax = net.gen.at[index, "max_q_mvar"]
            expected = min(max(expected, qmin), qmax)
        measured = net.res_gen.at[index, "q_mvar"]
        if not isclose(measured, expected, rel_tol=0, abs_tol=max(1e-3, 2 * VOLTAGE_TOLERANCE_PU * gain)):
            raise ValueError(f"{machine['source_machine']}: droop solve gave {measured:.6g} Mvar, expected {expected:.6g} Mvar")


def initialize_droop(net, machines):
    """Seed each controller from the current topology's preliminary AC solution."""
    for machine in machines:
        index = machine["gen_index"]
        active = bool(net.gen.at[index, "in_service"])
        controller_index = machine["voltage_controller_index"]
        net.controller.loc[[controller_index, machine["droop_controller_index"]], "in_service"] = active
        if active:
            control = net.controller.at[controller_index, "object"]
            control.converged = False
            control.output_element_in_service = [True]
            q = net.res_gen.at[index, "q_mvar"]
            control.set_point = machine["v_set_pu"] - (q - machine["q_set_mvar"]) / machine["gain_mvar_per_pu"]
