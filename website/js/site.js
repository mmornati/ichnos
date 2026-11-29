// Ichnos landing: copy buttons, and nothing else that the page needs to be read.
document.documentElement.classList.add("js");

for (const block of document.querySelectorAll(".code")) {
  const button = block.querySelector(".copy");
  const code = block.querySelector("pre");
  if (!button || !code || !navigator.clipboard) { if (button) button.hidden = true; continue; }
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(code.innerText);
      button.textContent = "Copied";
      button.dataset.done = "";
    } catch {
      button.textContent = "Select and copy";
    }
    setTimeout(() => { button.textContent = "Copy"; delete button.dataset.done; }, 1800);
  });
}
