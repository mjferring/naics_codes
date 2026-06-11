const state = {
  offset: 0,
  total: 0,
  loaded: 0,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function escapeAttr(value) {
  return escapeHtml(value).replaceAll("`", "&#96;");
}

function money(value) {
  if (value === null || value === undefined || value === "") return "Unknown";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(value);
}

function number(value) {
  if (value === null || value === undefined || value === "") return "Unknown";
  return new Intl.NumberFormat("en-US").format(value);
}

function text(value, fallback = "Unknown") {
  return escapeHtml(value === null || value === undefined || value === "" ? fallback : value);
}

function urlAttr(value) {
  const raw = String(value || "");
  if (!/^https?:\/\//i.test(raw) && !/^mailto:/i.test(raw)) return "#";
  return escapeAttr(raw);
}

function qualityClass(score) {
  if (score < 55) return "low";
  if (score < 70) return "mid";
  return "";
}

const INTEL_TYPE_META = {
  buying_signal:   { label: "Buying Signal",  cls: "type-buying" },
  hiring:          { label: "Hiring",          cls: "type-hiring" },
  news:            { label: "News",            cls: "type-news" },
  customer_signal: { label: "Customer",        cls: "type-customer" },
  social:          { label: "Social",          cls: "type-social" },
  company_page:    { label: "Page",            cls: "type-page" },
};

function params() {
  const p = new URLSearchParams();
  ["q", "naics", "state", "min_score", "min_marketing", "sort", "dir"].forEach((id) => {
    const value = $(id).value.trim();
    if (value && !((id === "min_score" || id === "min_marketing") && value === "0")) p.set(id, value);
  });
  return p;
}

async function loadStats() {
  const res = await fetch("/api/stats");
  const data = await res.json();
  const s = data.summary || {};
  $("metrics").innerHTML = [
    ["Companies", number(s.companies || 0)],
    ["Avg quality", s.avg_score ? Number(s.avg_score).toFixed(1) : "0.0"],
    ["Avg marketing", s.avg_marketing_score ? Number(s.avg_marketing_score).toFixed(1) : "0.0"],
    ["With websites", number(s.with_websites || 0)],
    ["With emails", number(s.with_emails || 0)],
    ["With phones", number(s.with_phones || 0)],
    ["Intel items", number(s.intel_items || 0)],
  ]
    .map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`)
    .join("");
}

function renderRow(company) {
  return `
    <tr data-id="${company.id}">
      <td>
        <a class="company-name company-link" href="/company/${company.id}">${text(company.name)}</a>
        <div class="subtle">${company.website ? `<a href="${urlAttr(company.website)}" target="_blank" rel="noreferrer">${text(company.website)}</a>` : "No website"}</div>
      </td>
      <td>
        <div>${text(company.primary_naics)}</div>
        <div class="subtle">${text(company.naics_title, "")}</div>
      </td>
      <td>
        <div>${[company.city, company.state].filter(Boolean).join(", ") || "Unknown"}</div>
        <div class="subtle">${text(company.postal_code, "")}</div>
      </td>
      <td>
        <div>${text(company.phone)}</div>
        <div class="subtle">${text(company.email, "")}</div>
      </td>
      <td>
        <div>${number(company.employee_count)} employees</div>
        <div class="subtle">${money(company.annual_revenue)}</div>
      </td>
      <td><span class="badge ${qualityClass(company.quality_score)}">${company.quality_grade} ${company.quality_score}</span></td>
      <td><span class="badge ${qualityClass(company.marketing_score)}">${company.marketing_grade} ${company.marketing_score}</span></td>
      <td><button class="paint-toggle" data-id="${company.id}" data-val="${company.paint_unlikely ? 1 : 0}" title="Mark as paint unlikely">${company.paint_unlikely ? "Unlikely" : "+"}</button></td>
    </tr>
  `;
}

async function loadCompanies(append = false) {
  if (!append) state.offset = 0;

  const filterParams = params();
  const filterStr = filterParams.toString();
  const p = new URLSearchParams(filterStr);
  p.set("limit", "200");
  p.set("offset", String(state.offset));

  const res = await fetch(`/api/companies?${p}`);
  const data = await res.json();
  state.total = data.total;

  const rows = data.companies.map(renderRow).join("");

  if (append) {
    $("companies").innerHTML += rows;
    state.loaded += data.companies.length;
  } else {
    $("total").textContent = `${number(data.total)} companies`;
    $("activeFilters").textContent = filterStr ? filterStr.replaceAll("&", " | ") : "No active filters";
    $("companies").innerHTML = rows;
    state.loaded = data.companies.length;
  }

  updateLoadMore();
}

function updateLoadMore() {
  const btn = $("loadMore");
  if (!btn) return;
  const remaining = state.total - state.loaded;
  if (remaining > 0) {
    btn.textContent = `Load ${Math.min(200, remaining).toLocaleString()} more (${number(remaining)} remaining)`;
    btn.style.display = "";
  } else {
    btn.style.display = "none";
  }
}

async function reload() {
  await loadStats();
  await loadCompanies();
}

async function importCsv(event) {
  event.preventDefault();
  const file = $("csvFile").files[0];
  if (!file) {
    setImportStatus("Choose a CSV file first.", "error");
    return;
  }

  setImportStatus("Reading CSV...", "");
  const csv = await file.text();
  const source = $("importSource").value.trim() || file.name || "browser_upload";

  setImportStatus("Importing companies...", "");
  const res = await fetch("/api/import-csv", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name, source, csv }),
  });
  const data = await res.json();
  if (!res.ok) {
    setImportStatus(data.message || "CSV import failed.", "error");
    return;
  }

  $("csvFile").value = "";
  setImportStatus(`Imported ${number(data.imported)} companies from ${data.source}.`, "success");
  await reload();
}

async function addCompany(event) {
  event.preventDefault();
  const name = $("addName").value.trim();
  if (!name) {
    setAddCompanyStatus("Company name is required.", "error");
    return;
  }
  const payload = {
    name,
    website: $("addWebsite").value.trim() || null,
    phone: $("addPhone").value.trim() || null,
    email: $("addEmail").value.trim() || null,
    street: $("addStreet").value.trim() || null,
    city: $("addCity").value.trim() || null,
    state: $("addState").value.trim() || null,
    naics_code: $("addNaics").value.trim() || null,
  };
  setAddCompanyStatus("Adding...", "");
  const res = await fetch("/api/companies", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    setAddCompanyStatus(data.message || "Failed to add company.", "error");
    return;
  }
  $("addCompanyForm").reset();
  setAddCompanyStatus(`Added company (ID ${data.company_id}).`, "success");
  await reload();
}

function setAddCompanyStatus(message, tone) {
  $("addCompanyStatus").textContent = message;
  $("addCompanyStatus").className = `import-status ${tone || ""}`.trim();
}

async function runEdgarEnrich(event) {
  event.preventDefault();
  const payload = {
    naics: $("naics").value.trim(),
    state: $("state").value.trim(),
    limit: $("edgarLimit").value,
  };
  setEdgarStatus("Fetching SEC EDGAR filings. This may take a moment...", "");
  const res = await fetch("/api/edgar", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    setEdgarStatus(data.message || "SEC EDGAR search failed.", "error");
    return;
  }
  setEdgarStatus(
    `Checked ${number(data.companies_checked)} companies, added ${number(data.intel_added)} filing records.`,
    "success"
  );
  await reload();
}

function setEdgarStatus(message, tone) {
  $("edgarStatus").textContent = message;
  $("edgarStatus").className = `import-status ${tone || ""}`.trim();
}

async function runSpider(event) {
  event.preventDefault();
  const payload = {
    naics: $("naics").value.trim(),
    state: $("state").value.trim(),
    limit: numberOrNull($("spiderLimit").value),
    max_pages: numberOrNull($("spiderMaxPages").value) || 5,
  };
  await startJob("/api/spider", payload, "spider");
}

async function runWebsiteDiscovery(event) {
  event.preventDefault();
  const payload = {
    naics: $("naics").value.trim(),
    state: $("websiteDiscoverState").value.trim() || $("state").value.trim(),
    limit: numberOrNull($("websiteDiscoverLimit").value),
    include_existing: true,
    use_ai: true,
    promote: $("websiteDiscoverPromote").checked,
  };
  await startJob("/api/website-discover", payload, "websiteDiscover");
}

async function runAiExtract(event) {
  event.preventDefault();
  const payload = {
    naics: $("naics").value.trim(),
    state: $("state").value.trim(),
    limit: numberOrNull($("aiExtractLimit").value),
    max_pages: numberOrNull($("aiExtractMaxPages").value) || 5,
    promote: $("aiExtractPromote").checked,
    allow_insecure_tls: $("aiExtractInsecureTls").checked,
  };
  await startJob("/api/ai-extract", payload, "aiExtract");
}

function numberOrNull(value) {
  const textValue = String(value || "").trim();
  return textValue ? Number(textValue) : null;
}

async function startJob(url, payload, prefix) {
  setJobStatus(prefix, "Starting job...", "", 0);
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    setJobStatus(prefix, data.message || "Job failed to start.", "error", 0);
    return;
  }
  pollJob(data.job_id, prefix);
}

async function pollJob(jobId, prefix) {
  const res = await fetch(`/api/jobs/${jobId}`);
  const job = await res.json();
  if (!res.ok) {
    setJobStatus(prefix, "Could not read job progress.", "error", 0);
    return;
  }

  const latest = job.latest || {};
  const detail = latest.company_name ? ` · ${latest.company_name}` : "";
  const count = job.total ? `${number(job.current)} / ${number(job.total)}` : "Starting";
  setJobStatus(prefix, `${count} · ${job.message || job.status}${detail}`, job.status === "failed" ? "error" : "", job.percent || 0);

  if (job.status === "running") {
    window.setTimeout(() => pollJob(jobId, prefix), 1500);
    return;
  }

  if (job.status === "completed") {
    setJobStatus(prefix, job.message || "Job completed.", "success", 100);
    await reload();
  }
}

function setJobStatus(prefix, message, tone, percent) {
  const progress = $(`${prefix}Progress`);
  const status = $(`${prefix}Status`);
  const fill = progress.querySelector(".job-progress-bar span");
  progress.hidden = false;
  status.textContent = message;
  status.className = `import-status ${tone || ""}`.trim();
  fill.style.width = `${Math.max(0, Math.min(percent || 0, 100))}%`;
}

function setImportStatus(message, tone) {
  $("importStatus").textContent = message;
  $("importStatus").className = `import-status ${tone || ""}`.trim();
}

function exportCsv() {
  const p = params();
  window.location.href = `/api/export-csv?${p.toString()}`;
}

$("addCompanyForm").addEventListener("submit", addCompany);
$("importForm").addEventListener("submit", importCsv);
$("edgarForm").addEventListener("submit", runEdgarEnrich);
$("spiderForm").addEventListener("submit", runSpider);
$("websiteDiscoverForm").addEventListener("submit", runWebsiteDiscovery);
$("aiExtractForm").addEventListener("submit", runAiExtract);
$("apply").addEventListener("click", reload);
$("refresh").addEventListener("click", reload);
$("exportCsv").addEventListener("click", exportCsv);
["q", "naics", "state", "min_score", "min_marketing"].forEach((id) => {
  $(id).addEventListener("keydown", (event) => {
    if (event.key === "Enter") reload();
  });
});
$("sort").addEventListener("change", reload);
$("dir").addEventListener("change", reload);

$("companies").addEventListener("click", async (event) => {
  const btn = event.target.closest(".paint-toggle");
  if (btn) {
    event.stopPropagation();
    const id = btn.dataset.id;
    const newVal = btn.dataset.val === "1" ? "0" : "1";
    btn.disabled = true;
    await fetch(`/api/companies/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ table: "company", field: "paint_unlikely", value: newVal }),
    });
    // Remove the row from main view when marked unlikely
    if (newVal === "1") {
      btn.closest("tr").remove();
      state.total = Math.max(0, (state.total || 0) - 1);
      $("total").textContent = `${number(state.total)} companies`;
    } else {
      btn.dataset.val = newVal;
      btn.textContent = "+";
      btn.disabled = false;
    }
    return;
  }
  // Click on company name link is handled natively — no detail panel needed
});

$("loadMore").addEventListener("click", async () => {
  state.offset += 200;
  await loadCompanies(true);
});

reload();
