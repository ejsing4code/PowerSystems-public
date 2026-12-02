This repository accompanies a student project for DTU’s course 46700 Introduction to Electric Power Systems.
# PowerSystems

This project converts a PowerFactory operating point to pandapower JSON and uses a modified version of CONDUCTOR to run nominal load flow and contingency studies.

## Getting started

Clone the repository with its pinned CONDUCTOR submodule.

```powershell
git clone --recurse-submodules https://github.com/ejsing4code/PowerSystems-public.git
```

Follow the [converter setup guide](powerfactory-to-pandapower/README.md) to install dependencies, run the tests, and convert your own PowerFactory project using the [notebook](powerfactory-to-pandapower/PFD_to_Pandapower.ipynb) or the command-line exporter. PowerFactory archives and raw network exports are kept outside this repository.

## CONDUCTOR integration

The [pinned CONDUCTOR fork](https://github.com/ejsing4code/CONDUCTOR/tree/e6260e2cb9d654a148f71c1eddacb491390269ed) uses the converter’s shared limit-aware solver for compatible imports. See the [notebook and integration overview](notebook-conductor-changes.md) and [CONDUCTOR code changes](conductor-code-changes.md) for details.

## Report companion

The [saved CONDUCTOR session](https://ejsing4code.github.io/PowerSystems-public/conductor_session_20261201_1457.html) contains the charts and conversation used as a report reference. Download the HTML and open it in a browser to explore the charts.
