const filters = document.querySelector("[data-filters]");

if (filters) {
    const buttons = filters.querySelectorAll("[data-filter]");
    const cards = document.querySelectorAll("#transaksi [data-role]");

    for (const button of buttons) {
        button.addEventListener("click", () => {
            const role = button.dataset.filter;
            for (const option of buttons) {
                option.setAttribute("aria-pressed", option === button);
            }
            for (const card of cards) {
                card.hidden = role !== "all" && card.dataset.role !== role;
            }
        });
    }
    filters.hidden = false;
}
