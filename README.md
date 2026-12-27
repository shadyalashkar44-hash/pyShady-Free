# pyShady Free

Free, open-source Revit tools for architects, built by an architect.

| Tool | What it does |
|---|---|
| **Openings Sheet** | Makes a door/window legend sheet from a schedule: elevation, plan and Type Mark of each type in a table. Also works for curtain walls you pick. *Update* refreshes it. |
| **Super Filter** | Finds elements by their parameter values, then selects, deletes, changes type or edits a parameter on all of them. Tags can be filtered by the element they tag, and elements by the room they are in. |
| **Join Categories** | Joins every element of one category with every touching element of another, with the cut order you choose. Filter by level, whole model or active view. |

## Install

1. Install [pyRevit](https://github.com/pyrevitlabs/pyRevit).
2. Download this repository (**Code > Download ZIP**) and unzip it.
3. In Revit, open **pyRevit > Settings > Custom Extension Directories** and add the unzipped folder, the one that contains `pyShady-Free.extension`.
4. Save and reload pyRevit. The **pyShady Free** tab appears.

Openings Sheet needs one Legend view with one legend component in the project, because Revit cannot create these from scratch.

Try the tools on a copy of your model first. Super Filter can delete and edit many elements at once.

## Contributing

Bug reports and pull requests are welcome. Please include your Revit version, your pyRevit version and the steps to reproduce the problem.

## Licence

MIT, see [LICENSE](LICENSE). A separate paid edition, pyShady, has more tools; its code is not part of this repository.

Not made or endorsed by Autodesk. Revit is a trademark of Autodesk, Inc.
