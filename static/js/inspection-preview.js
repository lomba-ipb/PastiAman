const playback = document.getElementById("playback");

playback.addEventListener("htmx:beforeSwap", () => {
    if (playback.contains(document.activeElement)) playback.focus({preventScroll: true});
});

playback.addEventListener("htmx:afterRequest", (event) => {
    if (event.detail.successful) return;
    const button = playback.querySelector("button");
    playback.querySelector("#running")?.remove();
    playback.querySelector('[role="alert"]').hidden = false;
    button.textContent = "Coba lagi";
    button.hidden = false;
});
