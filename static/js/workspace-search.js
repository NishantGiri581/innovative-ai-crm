(function () {
  const palette = document.getElementById("command-palette");
  const topSearch = document.getElementById("workspace-search");
  const input = palette.querySelector('input[type="search"]');
  const results = palette.querySelector(".palette-results");
  let timer;
  let pending;

  function updateResults() {
    window.clearTimeout(timer);
    if (pending) pending.abort();
    results.replaceChildren();
    const query = input.value.trim();
    if (!query) return;

    timer = window.setTimeout(async function () {
      const request = new AbortController();
      pending = request;
      const url = new URL(input.form.action);
      url.search = new URLSearchParams({q: query, fragment: "1"});
      try {
        const response = await fetch(url, {signal: request.signal});
        if (!response.ok) throw new Error("Search failed");
        const html = new DOMParser().parseFromString(await response.text(), "text/html");
        const content = html.getElementById("workspace-results");
        if (!content) throw new Error("Search session unavailable");
        if (!request.signal.aborted) results.replaceChildren(content);
      } catch (error) {
        if (error.name !== "AbortError") results.textContent = "Press Enter to open the full search page.";
      }
    }, 220);
  }

  input.addEventListener("input", updateResults);
  palette.addEventListener("close", function () {
    window.clearTimeout(timer);
    if (pending) pending.abort();
    results.replaceChildren();
  });
  document.addEventListener("keydown", function (event) {
    if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
    event.preventDefault();
    if (typeof palette.showModal !== "function") {
      topSearch.focus({preventScroll: true});
      return;
    }
    if (!palette.open) {
      input.value = topSearch.value;
      palette.showModal();
      updateResults();
    }
    input.focus({preventScroll: true});
  });
}());
