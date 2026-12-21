---
name: evv-install
description: Guide creation of an Evv Product repository. For CLI setup use evv-setup.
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
`components` section of `product.json` when using Product Composition. Keep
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

For installation requests, follow the sibling `evv-setup/SKILL.md` from the Evv plugin. If only this skill is installed, refer to the EmbeddedWorkbench checkout's `docs/setup.md`.
