// Fill the audiobook form from a Spotify link.
// Pasting/typing a link fills only empty fields; the "Fetch details" button overwrites them.
(function () {
  const form = document.getElementById("book-form");
  const urlInput = document.getElementById("id_spotify_url");
  if (!form || !urlInput) return;

  const FIELDS = ["spotify_url", "title", "subtitle", "byline", "description", "length", "cover_url", "genre"];
  const SPOTIFY = /^(https?:\/\/open\.spotify\.com\/|spotify:)/;

  const row = document.createElement("div");
  row.className = "lookup-row";
  urlInput.parentNode.insertBefore(row, urlInput);
  row.appendChild(urlInput);
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn btn-sm btn-outline";
  btn.textContent = "Fetch details";
  row.appendChild(btn);
  const status = document.createElement("small");
  status.className = "lookup-status";
  row.after(status);

  const preview = document.getElementById("cover-preview");
  const coverInput = document.getElementById("id_cover_url");
  function showCover() {
    const src = coverInput && coverInput.value.trim();
    if (!preview) return;
    preview.hidden = !src;
    if (src) preview.querySelector("img").src = src;
  }
  if (coverInput) coverInput.addEventListener("change", showCover);

  function say(text, kind) {
    status.textContent = text;
    status.className = "lookup-status" + (kind ? " " + kind : "");
  }

  let lastLooked = "";
  async function lookup(overwrite) {
    const value = urlInput.value.trim();
    if (!value) return say("Paste a Spotify link first.", "error");
    if (!overwrite && value === lastLooked) return;
    lastLooked = value;
    btn.disabled = true;
    say("Looking it up on Spotify…");
    try {
      const res = await fetch(form.dataset.lookupUrl + "?url=" + encodeURIComponent(value), {
        headers: { Accept: "application/json" },
      });
      const data = await res.json();
      if (!res.ok) return say(data.error || "Lookup failed.", "error");
      const filled = [];
      for (const name of FIELDS) {
        const el = document.getElementById("id_" + name);
        if (!el || !data[name]) continue;
        if (overwrite || name === "spotify_url" || !el.value.trim()) {
          if (el.value !== data[name] && name !== "spotify_url") filled.push(el.labels[0] ? el.labels[0].textContent : name);
          el.value = data[name];
        }
      }
      showCover();
      say(filled.length ? "Filled in: " + filled.join(", ").toLowerCase() + ". Check and adjust anything you like."
                        : "Nothing new to fill in.", "ok");
    } catch (e) {
      say("Couldn't reach the server. Try again.", "error");
    } finally {
      btn.disabled = false;
    }
  }

  btn.addEventListener("click", () => lookup(true));
  urlInput.addEventListener("paste", () => setTimeout(() => SPOTIFY.test(urlInput.value.trim()) && lookup(false), 0));
  urlInput.addEventListener("change", () => SPOTIFY.test(urlInput.value.trim()) && lookup(false));
})();
