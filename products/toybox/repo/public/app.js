// Client of the toy game: asks the server for a race and shows the final positions. No state of its own.
const form = document.getElementById("race-form");
const statusEl = document.getElementById("status");
const track = document.getElementById("track");

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const seed = document.getElementById("seed").value.trim();
  statusEl.textContent = "Racing…";
  track.replaceChildren();
  const res = await fetch(`/api/race?seed=${encodeURIComponent(seed)}`);
  const body = await res.json();
  if (!res.ok) {
    statusEl.textContent = `Error: ${body.error}`;
    return;
  }
  const last = body.log[body.log.length - 1].positions;
  for (const [id, pos] of Object.entries(last)) {
    const li = document.createElement("li");
    li.dataset.cart = id;
    li.textContent = `${id}: ${pos}`;
    if (id === body.winner) li.classList.add("winner");
    track.append(li);
  }
  statusEl.textContent = `Winner: ${body.winner} in ${body.turns} turns (seed ${body.seed})`;
});
