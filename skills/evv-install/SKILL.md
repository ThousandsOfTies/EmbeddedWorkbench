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
  src/
  repos/app/
  repos/board/
  repos/tools/
```

Record the actual application, board, and shared tool paths in the
`components` section of `product.json` when using GAR composition. Keep
Product-specific wiring in `hardware/connections.csv` and define it before
implementing the simulator or physical I/O. Use the wiring definition for both.
Use Git submodules if the user wants to pin revisions of separately managed
repositories. Follow the user's preferred structure or the conventions of an
existing Product.

Keep Product-owned source in `src/` or the Product's existing source directory.
For several Products built from one application, use a Product repository per
board. Integrate shared changes into each component's main branch first, then
validate and pin those commits in each Product's main branch.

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
