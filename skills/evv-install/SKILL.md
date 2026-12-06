---
name: evv-install
description: Set up the Embedded Workbench evv command on Windows, or guide creation of a new Embedded Workbench or GAR Product repository after setup.
---

## Create a Product repository

When the user asks to create a new Product, propose this layout if they have no
preferred structure:

```text
my-product/
  product.json
  hardware/connections.csv
  sources/<application>/
  sources/<board>/
  sources/gar-tools/
```

Record the actual application, board, and shared tool paths in the
`components` section of `product.json` when using GAR composition. Keep
Product-specific wiring in `hardware/connections.csv` and define it before
implementing the simulator or physical I/O. Use the wiring definition for both.
Use Git submodules if the user wants to pin revisions of separately managed
repositories. Follow the user's preferred structure or the conventions of an
existing Product.

For several Products built from one application repository, suggest a separate
Product branch for each board. On each Product branch, pin the application
branch under `sources/app/` and the board repository under `sources/board/`.
Keep the manifest and wiring on the Product branch.

## Set up evv

Use this section for installation and setup requests. Install the current `evv` CLI and verify it by running a local test command. The check only needs Python 3.11 or later. Hardware and simulator setup are separate tasks.

1. Find the Embedded Workbench checkout. Reuse the user's checkout if its `pyproject.toml` defines the `embedded-workbench` project and the `evv` script. Otherwise use the Embedded Workbench repository URL supplied by the user or recorded in the installed skill's GitHub source metadata. Clone it into a new directory. Use the recorded pin when present and keep existing checkouts and changes intact. Ask for the repository URL only when there is no checkout or source to use.
2. In the checkout, create `.venv` with `python -m venv .venv` using Python 3.11 or later. Reuse an existing `.venv` if its Python works. Install and run the check from the checkout:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install .
   .\.venv\Scripts\evv.exe --help
   .\.venv\Scripts\evv.exe test -- .\.venv\Scripts\python.exe -c "print('evv ready')"
   ```

3. Confirm that the test prints `evv ready` and exits successfully. Report the checkout and the path to `evv.exe`. If a prerequisite or an installation step failed, report that specific condition and any checks that passed.
