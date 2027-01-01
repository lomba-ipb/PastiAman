const refresh = document.getElementById("refresh");
const photoError = document.getElementById("photo-error");

if (photoError) {
    const cover = document.querySelector("button[popovertarget=zoom]");
    const zoom = document.getElementById("zoom");
    const images = [cover.querySelector("img"), zoom.querySelector("img")];
    const retry = photoError.querySelector("button");
    const source = images[0].src;
    let attempt = 0;

    function updatePhoto() {
        if (!images.every(image => image.complete)) return;
        const unavailable = images.some(image => !image.naturalWidth);
        if (unavailable && zoom.matches(":popover-open")) zoom.hidePopover();
        cover.hidden = unavailable;
        photoError.hidden = !unavailable;
        retry.disabled = false;
    }

    retry.addEventListener("click", () => {
        retry.disabled = true;
        const url = source + "?retry=" + ++attempt;
        for (const image of images) image.src = url;
    });
    for (const image of images) {
        image.addEventListener("load", updatePhoto);
        image.addEventListener("error", updatePhoto);
    }
    updatePhoto();
}

refresh.addEventListener("htmx:beforeRequest", (event) => {
    if (event.detail.requestConfig.verb !== "post") return;
    const button = refresh.querySelector("#advance");
    button.disabled = true;
    button.textContent = "Memeriksa foto…";
});

refresh.addEventListener("htmx:afterRequest", (event) => {
    const { xhr, requestConfig, successful } = event.detail;
    const reload = refresh.querySelector("[hx-get]");
    if (requestConfig.verb === "post" && [204, 409].includes(xhr.status)) {
        // Wait for HTMX to release the shared request lock before reading the checkpoint.
        setTimeout(() => reload.click(), 0);
        return;
    }
    if (successful) return;
    if ([401, 403, 404].includes(xhr.status)) {
        const notice = document.createElement("p");
        notice.setAttribute("role", "alert");
        notice.className = "panel col-span-full mt-5 p-4";
        notice.textContent = "Hasil pemeriksaan tidak tersedia.";
        document.querySelector("main").replaceChildren(notice);
        return;
    }
    const message = refresh.querySelector("p");
    message.textContent = "Pembaruan gagal. Hasil terakhir tetap ditampilkan.";
    message.className = "mb-2 text-red-700";
    refresh.querySelector("form")?.remove();
    reload.hidden = false;
});

window.addEventListener("pageshow", (event) => {
    if (event.persisted) location.reload();
});
