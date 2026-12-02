# PowerFactory to pandapower

Convert one operating point from a PowerFactory project into pandapower JSON. The export represents the selected study case and operation scenario. Supply your own PowerFactory project or `.pfd` archive.

## Setup

The tested setup uses 64-bit Python 3.12 and pandapower 3.5.6. Live conversion also requires a licensed PowerFactory installation and its matching Python API. The tested PowerFactory version is 2025 SP3. The converter tests and solving an existing JSON run without PowerFactory.

Install the Python dependencies in a Python 3.12 environment. The notebook also uses `ipykernel` and `xlsxwriter`.

```powershell
python -m pip install "pandapower==3.5.6"
python -m pip install ipykernel xlsxwriter
```

<a id="estonia17-zip-export"></a>

## Export with the notebook

1. Open [PFD_to_Pandapower.ipynb](PFD_to_Pandapower.ipynb) and select the Python 3.12 kernel. Close other PowerFactory sessions that use the same local database.
2. In the settings cell, set `PF_INSTALL` to your PowerFactory installation, `PF_USER` to your PowerFactory database user, and `WORK_DIR` to the `powerfactory-to-pandapower` folder.
3. Set `SOURCE_MODE` to `"existing"` and enter `EXISTING_PROJECT_NAME` to use an existing project. To import an archive into a new project copy, set `SOURCE_MODE` to `"pfd"` and enter your archive path in `PFD_FILE`.
4. Set `STUDY_CASE`, `SCENARIO`, and `ACTIVE_VARIATIONS` for the operating point you want. Use the exact PowerFactory names. Set `SCENARIO = None` for a project without operation scenarios.
5. Set `OUTPUT_DIR` and `OUTPUT_STEM`. Run the cells in order through the export and review the comparison with the source results. The notebook solves a JSON round trip before saving the limit-aware JSON, then writes an Excel inspection workbook. Use the JSON in CONDUCTOR.

Shut down the notebook kernel when finished to release the PowerFactory session.

## Export from PowerShell

Run from the PowerSystems repository root. Replace the installation path and names with yours. The CLI uses a project already present in the PowerFactory database.

```powershell
$env:PYTHONPATH = 'C:\path\to\PowerFactory\Python\3.12'
python -B .\powerfactory-to-pandapower\scripts\export_powerfactory.py `
  --project 'Your project' --study-case 'Your study case' `
  --scenario 'Your operation scenario' --fold-load-scaling `
  "$env:TEMP\network.json"
```

Use `--no-scenario` in place of `--scenario` when exporting with no active operation scenario. Use a new output filename. The CLI restores the study case’s previous scenario, solves the JSON round trip, and reports differences and match counts for available reference results.

`--fold-load-scaling` stores scaled load P and Q directly in the setpoints CONDUCTOR reads. The CLI writes a standard export. Use the notebook when you need the external-grid Q limits and solver settings captured for the limit-aware workflow.

## Load the JSON in CONDUCTOR

From the PowerSystems root, initialize the pinned submodule with `git submodule update --init --recursive`. Follow the [CONDUCTOR setup guide](../CONDUCTOR/README.md) to start the application. Keep CONDUCTOR in the PowerSystems checkout so its modified integration can find the shared solver.

Upload the JSON and choose **Nominal point** for comparison with the PowerFactory operating point. The modified CONDUCTOR integration selects `powerfactory_limit_aware` when the export contains supported slack-limit metadata. Ordinary JSON uses the standard pandapower path.

## Conversion limits

- The limit-aware notebook requires a converged balanced AC PowerFactory load flow, one active external grid, and no generator slack. It supports fixed external-grid Q bounds. Remote voltage control, external-grid P–Q capability curves with Q limits enabled, and active-power distribution are outside this workflow.
- The CLI supports specific `Lod-1` voltage-dependent loads by approximating them as ZIP loads. The fit matches value and slope at 1 pu and assumes that the source load reference voltage equals the pandapower bus voltage base. The current notebook uses pandapower’s standard mapper.
- For supported synchronous-machine local voltage droop, the CLI preserves the relationship between terminal voltage and reactive output. Use `solve_export()` in `scripts/load_flow_solver.py` to run a droop-aware export directly in Python. Use `solve_with_limits()` for notebook exports with external-grid limit metadata.
- For a new project, compare voltages and angles, active and reactive power, branch loading and losses, transformer taps, and generator aggregation against PowerFactory at the same operating point. Check unmatched elements and compare representative outages separately when using contingency results.

## Run the tests

From the PowerSystems root, with the converter environment active:

```powershell
$env:NUMBA_DISABLE_JIT = '1'
python -B -m unittest discover -s .\powerfactory-to-pandapower\tests -v
Remove-Item Env:NUMBA_DISABLE_JIT
```

All 35 synthetic tests passed in the documented Python and pandapower setup. They cover scenario selection, JSON round trips, ZIP behavior, droop, and external-grid limits.
