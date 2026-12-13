# Demo data: credits and licenses

## Bundled characters (`demo/characters/`)

Both models are **CC0 1.0** (public domain dedication): they can be copied, modified and redistributed,
also commercially, without asking. Credit is not required; it is given here anyway. The license was checked
on 2026-12-13 through the Poly Pizza API (`/v1.1/model/<id>`, field `Licence`).

| Folder | Model | Author | Source | License |
|---|---|---|---|---|
| `cool-banana-guy/` | Cool Bannana Guy | Polygonal Mind | https://poly.pizza/m/TFlEjNafR1 | CC0 1.0 |
| `human-dude-guy/` | Human Dude Guy | hat_my_guy | https://poly.pizza/m/83DpVkzvWk | CC0 1.0 |

Each folder holds the original model file (`model.glb`, unchanged, as downloaded from Poly Pizza), its
thumbnail (`thumb.webp`, from Poly Pizza) and `character.json`: the orientation, the 15 joint markers and the
finger marks that Claude produced when the character was animated once in live mode (made with
`scripts/record_demo.py character`).

## Recorded search (`demo/search.json`)

A real search made once in live mode on 2026-12-13 (`scripts/record_demo.py search`): the style brief and
scores are Claude's; each result keeps the name, author, page link, license and credit line its library
reported (Sketchfab, Poly Pizza). Only the metadata and the thumbnail links are stored, not the models or
the thumbnails themselves (thumbnails load from the libraries' servers), except for the two bundled
characters above. Before using any of those models, open its page and check its license.
