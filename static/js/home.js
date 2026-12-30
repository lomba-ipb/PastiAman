function retryLocalPhoto(photo) {
    const { fallbackSrc, fallbackSrcset } = photo.dataset;
    if (!fallbackSrc || photo.src === new URL(fallbackSrc, document.baseURI).href) return;

    delete photo.dataset.fallbackSrc;
    const sources = photo.closest("picture")?.querySelectorAll("source[data-fallback-srcset]") ?? [];
    for (const source of sources) source.srcset = source.dataset.fallbackSrcset;
    if (fallbackSrcset) photo.srcset = fallbackSrcset;
    photo.src = fallbackSrc;
}

document.addEventListener("error", ({ target }) => {
    if (target instanceof HTMLImageElement) retryLocalPhoto(target);
}, true);

for (const photo of document.querySelectorAll("img[data-fallback-src]")) {
    if (photo.complete && !photo.naturalWidth) retryLocalPhoto(photo);
}

const gallery = document.querySelector("#cara-kerja ol");
const controls = document.querySelector("[data-gallery-controls]");
const [previous, next] = controls.querySelectorAll("button");
const statusText = controls.querySelector("output");
const stepWidth = () => gallery.children[1].offsetLeft - gallery.children[0].offsetLeft;

function updateGallery() {
    const total = gallery.children.length;
    const visible = Number(getComputedStyle(gallery).getPropertyValue("--count"));
    const first = Math.round(gallery.scrollLeft / stepWidth());
    previous.setAttribute("aria-disabled", first === 0);
    next.setAttribute("aria-disabled", first + visible >= total);
    const range = visible === 1 ? first + 1 : `${first + 1}–${first + visible}`;
    statusText.value = `${range} dari ${total}`;
    statusText.style.setProperty("--start", 100 * first / (total - visible) + "%");
    statusText.style.setProperty("--size", 100 * visible / total + "%");
}

function move(direction) {
    const arrow = direction < 0 ? previous : next;
    if (arrow.getAttribute("aria-disabled") === "true") return;

    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    gallery.scrollBy({ left: direction * stepWidth(), behavior: reduced ? "instant" : "smooth" });
}

previous.onclick = () => move(-1);
next.onclick = () => move(1);
gallery.addEventListener("scroll", updateGallery);
new ResizeObserver(updateGallery).observe(gallery);
let startX;
gallery.addEventListener("dragstart", event => event.preventDefault());
gallery.addEventListener("pointerdown", event => {
    if (event.pointerType === "mouse") {
        startX = event.clientX;
        gallery.setPointerCapture(event.pointerId);
    }
});
gallery.addEventListener("pointerup", event => {
    if (event.pointerType !== "mouse") return;
    const distance = startX - event.clientX;
    if (Math.abs(distance) > 40) move(Math.sign(distance));
});
