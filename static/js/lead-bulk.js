"use strict";

const selectAllLeads = document.getElementById("select-all-leads");
if (selectAllLeads) {
  const leadCheckboxes = Array.from(document.querySelectorAll('#bulk-reassign input[name="lead_ids"]'));
  selectAllLeads.addEventListener("change", () => {
    leadCheckboxes.forEach((checkbox) => {
      checkbox.checked = selectAllLeads.checked;
    });
  });
  leadCheckboxes.forEach((checkbox) => {
    checkbox.addEventListener("change", () => {
      selectAllLeads.checked = leadCheckboxes.length > 0 && leadCheckboxes.every((item) => item.checked);
      selectAllLeads.indeterminate = leadCheckboxes.some((item) => item.checked) && !selectAllLeads.checked;
    });
  });
}
