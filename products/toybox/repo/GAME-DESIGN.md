# Toy Derby — game design

Kept by the role game-designer. The numbers live in `design/balance/carts.json`; this file says what they mean.

## Core loop
The player picks a seed and starts a race. Three carts roll along a straight track; the first over the line wins. A race
with the same seed is always the same race.

## Rules
1. Every turn each cart either stalls (moves 0) with its `stallChance`, or moves a whole number of cells between
   `minStep` and `maxStep`.
2. The race ends on the turn when the leader is at or past `trackLength`. A tie goes to the cart further along; then to
   the cart that stands earlier in the table.
3. A race that nobody finishes in `maxTurns` turns ends there; the leader wins.

## Carts
| id | Character | Steps | Stall chance |
|---|---|---|---|
| bolt | fast and unreliable | 1–6 | 0.20 |
| mule | slow and steady | 2–4 | 0.05 |
| frog | jumps far or not at all | 0–8 | 0.25 |

## Balance corridor
Three carts: the fair win rate is 1/3. A cart is inside the corridor while its win rate over at least 100 000 simulated
races is between 0.23 and 0.46. The simulation is `npm run sim`; the last report is `reports/sim.md`.

## Open questions
- Laps: the game has one lap. Whether a race may have several is the product owner's decision, not written here.
