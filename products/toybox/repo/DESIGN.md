# Toy Derby — design

Kept by the role designer. Tokens are the CSS variables of `public/style.css`.

## Tokens
| Token | Value | Where |
|---|---|---|
| `--bg` | `#101418` | page background |
| `--ink` | `#e8eef4` | text |
| `--accent` | `#ffb400` | the start button, the outline of the winner |
| `--lane` | `#1c242c` | a lane of the track |

## Screen
One screen: the title, the line «Made by AI agents», the seed field with the button «Start race», the status line, the
track with one lane per cart. The winner's lane has an outline in the accent colour.

## Texts
| Key | Text |
|---|---|
| status, before the first race | Press «Start race». |
| status, while racing | Racing… |
| status, after a race | Winner: <cart> in <turns> turns (seed <seed>) |
| status, error | Error: <the server's message> |
