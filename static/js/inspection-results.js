const refresh = document.getElementById("refresh");

refresh.addEventListener("htmx:afterRequest", (event) => {
    if (event.detail.successful) return;
    if ([401, 403, 404].includes(event.detail.xhr.status)) {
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
    refresh.querySelector("button").hidden = false;
});

window.addEventListener("pageshow", (event) => {
    if (event.persisted) location.reload();
});
