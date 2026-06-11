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

function text(value, fallback = "Unknown") {
  return escapeHtml(value === null || value === undefined || value === "" ? fallback : value);
}

function number(value) {
  if (value === null || value === undefined || value === "") return "Unknown";
  return new Intl.NumberFormat("en-US").format(value);
}

function money(value) {
  if (value === null || value === undefined || value === "") return "Unknown";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(value);
}

function companyIdFromPath() {
  const match = window.location.pathname.match(/\/company\/(\d+)/);
  return match ? Number(match[1]) : null;
}

function fact(label, value, edit = null) {
  const safeLabel = text(label);
  if (!edit) {
    return `<div class="fact"><span>${safeLabel}</span><strong>${value}</strong></div>`;
  }
  const raw = (edit.raw !== null && edit.raw !== undefined) ? escapeAttr(edit.raw) : "";
  const attrs = edit.execId
    ? `data-exec-id="${escapeAttr(edit.execId)}" data-field="${escapeAttr(edit.field)}"`
    : `data-table="${escapeAttr(edit.table)}" data-field="${escapeAttr(edit.field)}"`;
  return `<div class="fact"><span>${safeLabel}</span><strong class="editable-value" ${attrs} data-raw="${raw}" title="Click to edit">${value}</strong></div>`;
}

function formatFieldValue(field, value) {
  if (field === "paint_unlikely") return value ? "Unlikely" : "No";
  if (value === null || value === undefined || value === "") return "Unknown";
  if (field === "annual_revenue") return money(value);
  if (field === "employee_count") return number(value);
  if (field === "email") return `<a href="mailto:${escapeAttr(value)}">${text(value)}</a>`;
  if (field === "linkedin_url") return `<a href="${urlAttr(value)}" target="_blank" rel="noreferrer">Open</a>`;
  return text(value);
}

function link(url, label = "Open") {
  return url ? `<a href="${urlAttr(url)}" target="_blank" rel="noreferrer">${text(label)}</a>` : "Unknown";
}

function searchLink(label) {
  return label ? `<a href="/?q=${encodeURIComponent(label)}">${text(label)}</a>` : "Unknown";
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
  buying_signal:   { label: "Buying Signal",   cls: "type-buying" },
  hiring:          { label: "Hiring",           cls: "type-hiring" },
  news:            { label: "News",             cls: "type-news" },
  customer_signal: { label: "Customer Signal",  cls: "type-customer" },
  social:          { label: "Social",           cls: "type-social" },
  company_page:    { label: "Company Page",     cls: "type-page" },
};

let intelData = [];

function relativeDate(dateStr) {
  if (!dateStr) return "";
  const d = new Date(dateStr);
  if (isNaN(d)) return "";
  const days = Math.floor((Date.now() - d) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 30) return `${days}d ago`;
  if (days < 365) return `${Math.floor(days / 30)}mo ago`;
  return `${Math.floor(days / 365)}y ago`;
}

async function loadProfile() {
  const id = companyIdFromPath();
  if (!id) {
    renderError("Missing company id.");
    return;
  }

  const res = await fetch(`/api/companies/${id}`);
  const data = await res.json();
  if (data.error) {
    renderError("Company not found.");
    return;
  }

  renderProfile(data);
}

function renderError(message) {
  $("profileName").textContent = "Company not found";
  $("profileSubtitle").textContent = message;
  $("profileHero").innerHTML = `<div class="empty">${message}</div>`;
}

function renderProfile(data) {
  const c = data.company;
  const p = data.profile || {};
  document.title = `${c.name || "Company"} | Company Profile`;
  $("profileName").textContent = c.name;
  $("profileSubtitle").textContent = `${text(c.primary_naics, "No NAICS")} · ${[c.city, c.state].filter(Boolean).join(", ") || "Unknown location"}`;

  const paintLabel = c.paint_unlikely ? "Marked Unlikely" : "Paint Unlikely";
  const paintCls = c.paint_unlikely ? "profile-button paint-unlikely-active" : "profile-button paint-unlikely-btn";
  $("profileHero").innerHTML = `
    <div>
      <span class="eyebrow">Dedicated company profile</span>
      <h2>${text(c.name)}</h2>
      <p>${text(c.naics_title, "Company record with source-backed sales intelligence.")}</p>
    </div>
    <div class="hero-actions">
      <span class="badge ${qualityClass(c.quality_score)}">${c.quality_grade} ${c.quality_score}</span>
      <span class="badge ${qualityClass(c.marketing_score)}">Marketing ${c.marketing_grade} ${c.marketing_score}</span>
      ${c.website ? `<a class="profile-button" href="${urlAttr(c.website)}" target="_blank" rel="noreferrer">Website</a>` : ""}
      ${c.linkedin_url ? `<a class="profile-button" href="${urlAttr(c.linkedin_url)}" target="_blank" rel="noreferrer">LinkedIn</a>` : ""}
      <button class="${paintCls}" id="paintUnlikelyBtn" data-id="${c.id}" data-val="${c.paint_unlikely ? 1 : 0}">${paintLabel}</button>
    </div>
  `;

  document.getElementById("paintUnlikelyBtn").addEventListener("click", async function () {
    const btn = this;
    const id = btn.dataset.id;
    const current = btn.dataset.val === "1";
    const newVal = current ? "0" : "1";
    btn.disabled = true;
    btn.textContent = "Saving…";
    await fetch(`/api/companies/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ table: "company", field: "paint_unlikely", value: newVal }),
    });
    if (newVal === "1") {
      btn.textContent = "Finding next…";
      const res = await fetch(`/api/companies/${id}/next`);
      const data = await res.json();
      if (data.id) {
        window.location.href = `/company/${data.id}`;
      } else {
        btn.textContent = "Marked Unlikely";
        btn.className = "profile-button paint-unlikely-active";
        btn.dataset.val = "1";
        btn.disabled = false;
      }
    } else {
      btn.textContent = "Paint Unlikely";
      btn.className = "profile-button paint-unlikely-btn";
      btn.dataset.val = "0";
      btn.disabled = false;
    }
  });

  $("snapshot").innerHTML = [
    fact("Name", text(c.name), { table: "company", field: "name", raw: c.name }),
    fact("Phone", text(c.phone), { table: "company", field: "phone", raw: c.phone }),
    fact("Email", text(c.email), { table: "company", field: "email", raw: c.email }),
    fact("Website", text(c.website, "Unknown"), { table: "company", field: "website", raw: c.website }),
    fact("Fax", text(p.fax), { table: "profile", field: "fax", raw: p.fax }),
    fact("Employees", number(c.employee_count), { table: "company", field: "employee_count", raw: c.employee_count }),
    fact("Revenue", money(c.annual_revenue), { table: "company", field: "annual_revenue", raw: c.annual_revenue }),
    fact("LinkedIn", c.linkedin_url ? link(c.linkedin_url, "Open") : "Unknown", { table: "company", field: "linkedin_url", raw: c.linkedin_url }),
    fact("Paint Unlikely", c.paint_unlikely ? "Unlikely" : "No", { table: "company", field: "paint_unlikely", raw: c.paint_unlikely ? "1" : "0" }),
    fact("NAICS", text(c.primary_naics), { table: "company", field: "primary_naics", raw: c.primary_naics }),
    fact("Street", text(c.street), { table: "location", field: "street", raw: c.street }),
    fact("City", text(c.city), { table: "location", field: "city", raw: c.city }),
    fact("State", text(c.state), { table: "location", field: "state", raw: c.state }),
    fact("ZIP", text(c.postal_code), { table: "location", field: "postal_code", raw: c.postal_code }),
  ].join("");

  $("businessProfile").innerHTML = [
    fact("Parent company", text(p.parent_company_name), { table: "profile", field: "parent_company_name", raw: p.parent_company_name }),
    fact("Business type", text(p.type_of_business), { table: "profile", field: "type_of_business", raw: p.type_of_business }),
    fact("Location type", text(p.location_type), { table: "profile", field: "location_type", raw: p.location_type }),
    fact("Year established", text(p.year_established), { table: "profile", field: "year_established", raw: p.year_established }),
    fact("Square footage", text(p.square_footage), { table: "profile", field: "square_footage", raw: p.square_footage }),
    fact("Credit score", text(p.credit_score_alpha), { table: "profile", field: "credit_score_alpha", raw: p.credit_score_alpha }),
    fact("Federal contractor", text(p.federal_contractor), { table: "profile", field: "federal_contractor", raw: p.federal_contractor }),
    fact("Record type", text(p.record_type), { table: "profile", field: "record_type", raw: p.record_type }),
    fact("Source updated", text(p.source_last_updated)),
  ].join("");

  const descRaw = escapeAttr(p.description || "");
  $("description").innerHTML = `<div class="editable-text" data-table="profile" data-field="description" data-raw="${descRaw}">
    ${p.description ? `<p>${text(p.description)}</p>` : '<div class="subtle">Click to add a company description.</div>'}
    <span class="edit-hint">Click to edit</span>
  </div>`;

  $("quality").innerHTML = [
    fact("Score", c.quality_score),
    fact("Grade", c.quality_grade),
    fact("Marketing readiness", `${c.marketing_grade} ${c.marketing_score}`),
    fact("Campaign outlook", marketingOutlook(c.marketing_score)),
    fact("Last updated", text(c.updated_at)),
    fact("Intel items", number((data.intelligence || []).length)),
    fact("Verified fields", number((data.verifications || []).filter((item) => item.status === "verified").length)),
    fact("Verified absent", number((data.verifications || []).filter((item) => item.status === "verified_absent").length)),
    fact("Source observations", number((data.observations || []).length)),
  ].join("");

  $("verifications").innerHTML = (data.verifications || []).map((item) => `
    <div class="observation">
      <strong>${text(item.field_name)}</strong>: ${verificationLabel(item)}
      <div class="subtle">${text(item.source)} · confidence ${text(item.confidence)} · ${text(item.checked_at)}</div>
      ${item.note ? `<div>${text(item.note)}</div>` : ""}
    </div>
  `).join("") || '<div class="subtle">No field-level verification has run yet.</div>';

  const candidates = data.ai_candidates || [];
  $("aiCandidates").innerHTML = candidates.length
    ? candidates.map((item) => {
        const isPending = item.status === "pending" || item.status === "approved" || item.status === "rejected"
          ? item.status
          : "pending";
        const reviewable = item.status === "pending" || item.status === null;
        const statusLabel = { approved: "Approved", rejected: "Rejected", pending: "Pending" }[item.status] || text(item.status);
        const statusCls = item.status === "approved" ? "candidate-approved" : item.status === "rejected" ? "candidate-rejected" : "";
        let valueDisplay = text(item.field_value);
        if (item.candidate_type === "executive" || item.candidate_type === "location") {
          try {
            const parsed = JSON.parse(item.field_value);
            if (item.candidate_type === "executive") {
              const parts = [parsed.first_name, parsed.last_name, parsed.title, parsed.email, parsed.direct_phone].filter(Boolean);
              valueDisplay = text(parts.join(" · "));
            } else {
              const parts = [parsed.street, parsed.city, parsed.state, parsed.postal_code].filter(Boolean);
              valueDisplay = text(parts.join(", "));
            }
          } catch (_) { /* keep raw */ }
        }
        return `
        <div class="observation candidate-row ${statusCls}" data-candidate-id="${item.id}">
          <div class="candidate-header">
            <strong>${text(item.candidate_type)}.${text(item.field_name)}</strong>
            <span class="subtle candidate-status">${statusLabel} · confidence ${text(item.confidence)}</span>
          </div>
          <div class="candidate-value">${valueDisplay}</div>
          ${item.evidence ? `<div class="subtle">${text(item.evidence.slice(0, 200))}</div>` : ""}
          <div class="candidate-actions">
            ${item.source_url ? `<a href="${urlAttr(item.source_url)}" target="_blank" rel="noreferrer">Source</a>` : ""}
            ${reviewable ? `
              <button class="candidate-approve" data-id="${item.id}">Approve</button>
              <button class="candidate-reject" data-id="${item.id}">Reject</button>
            ` : ""}
          </div>
        </div>`;
      }).join("")
    : '<div class="subtle">No AI extraction candidates yet.</div>';

  $("aiCandidates").addEventListener("click", async (e) => {
    const approveBtn = e.target.closest(".candidate-approve");
    const rejectBtn = e.target.closest(".candidate-reject");
    const btn = approveBtn || rejectBtn;
    if (!btn) return;
    const action = approveBtn ? "approve" : "reject";
    const candidateId = btn.dataset.id;
    btn.disabled = true;
    btn.textContent = action === "approve" ? "Approving…" : "Rejecting…";
    try {
      const res = await fetch(`/api/candidates/${candidateId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
      });
      const result = await res.json();
      if (result.ok) {
        const row = $("aiCandidates").querySelector(`[data-candidate-id="${candidateId}"]`);
        if (row) {
          row.classList.remove("candidate-approved", "candidate-rejected");
          row.classList.add(action === "approve" ? "candidate-approved" : "candidate-rejected");
          row.querySelector(".candidate-status").textContent =
            (action === "approve" ? "Approved" : "Rejected") + ` · confidence ${row.querySelector(".candidate-status").textContent.split("confidence")[1] || ""}`.trim();
          row.querySelectorAll(".candidate-approve, .candidate-reject").forEach((b) => b.remove());
        }
      } else {
        btn.disabled = false;
        btn.textContent = action === "approve" ? "Approve" : "Reject";
        alert(result.message || "Action failed.");
      }
    } catch {
      btn.disabled = false;
      btn.textContent = action === "approve" ? "Approve" : "Reject";
    }
  });

  $("officialSources").innerHTML = (data.official_sources || []).map((item) => `
    <div class="observation">
      <strong>${text(item.table_name)}.${text(item.field_name)}</strong>: ${text(item.field_value)}
      <div class="subtle">${text(item.source)} · confidence ${text(item.confidence)} · ${text(item.updated_at)}</div>
      ${item.source_url ? `<a href="${urlAttr(item.source_url)}" target="_blank" rel="noreferrer">Open source</a>` : ""}
    </div>
  `).join("") || '<div class="subtle">No official field source records yet.</div>';

  $("executives").innerHTML = data.executives.map((exec) => `
    <div class="observation">
      <div class="facts compact-facts">
        ${fact("First name", text(exec.first_name), { execId: exec.id, field: "first_name", raw: exec.first_name })}
        ${fact("Last name", text(exec.last_name), { execId: exec.id, field: "last_name", raw: exec.last_name })}
        ${fact("Title", text(exec.title), { execId: exec.id, field: "title", raw: exec.title })}
        ${fact("Email", exec.email ? `<a href="mailto:${escapeAttr(exec.email)}">${text(exec.email)}</a>` : "Unknown", { execId: exec.id, field: "email", raw: exec.email })}
        ${fact("Direct phone", text(exec.direct_phone), { execId: exec.id, field: "direct_phone", raw: exec.direct_phone })}
        ${fact("LinkedIn", exec.linkedin_url ? `<a href="${urlAttr(exec.linkedin_url)}" target="_blank" rel="noreferrer">Open</a>` : "Unknown", { execId: exec.id, field: "linkedin_url", raw: exec.linkedin_url })}
      </div>
      <div class="subtle">${text(exec.source)}${exec.contact_confidence ? ` · contact confidence ${text(exec.contact_confidence)}` : ""}</div>
    </div>
  `).join("") || '<div class="subtle">No executive records.</div>';

  intelData = data.intelligence || [];
  if (intelData.length) {
    renderIntelTabs(intelData);
    renderIntelSection(intelData, "all");
  } else {
    $("intelTabs").innerHTML = "";
    $("intelList").innerHTML = `<div class="empty">No spider intelligence yet. Run <code>python3 -m business_intel.cli spider --limit 25</code> to look for company news, posts, feeds, careers pages, and social links.</div>`;
  }

  $("locations").innerHTML = data.locations.map((loc) => `
    <div class="observation">
      <strong>${text([loc.street, loc.city, loc.state, loc.postal_code].filter(Boolean).join(", ") || "Unknown")}</strong>
      <div class="subtle">${text([loc.county, loc.zip_four ? `ZIP+4 ${loc.zip_four}` : "", loc.carrier_route].filter(Boolean).join(" · "))}</div>
      <div class="subtle">${text(loc.source)} · confidence ${text(loc.confidence)}</div>
    </div>
  `).join("") || '<div class="subtle">No location records.</div>';

  $("naicsEvidence").innerHTML = data.naics.map((item) => `
    <div class="observation">
      <strong>${text(item.naics_code)}</strong> ${text(item.title, "")}
      <div class="subtle">${text(item.source)} · confidence ${text(item.confidence)}</div>
    </div>
  `).join("") || '<div class="subtle">No NAICS evidence.</div>';

  $("sicEvidence").innerHTML = data.sic.map((item) => `
    <div class="observation">
      <strong>${text(item.sic_code)}</strong> ${text(item.title, "")}
      <div class="subtle">${text(item.source)} · confidence ${text(item.confidence)}</div>
    </div>
  `).join("") || '<div class="subtle">No SIC evidence.</div>';

  $("expenses").innerHTML = data.expenses.map((item) => `
    <div class="observation">
      <strong>${text(item.expense_type)}</strong>
      <div>${text(item.expense_range)}</div>
      <div class="subtle">${text(item.source)}</div>
    </div>
  `).join("") || '<div class="subtle">No expense estimates.</div>';

  $("spiderRuns").innerHTML = data.spider_runs.map((run) => `
    <div class="observation">
      <strong>${text(run.status)}</strong>
      <div class="subtle">${text(run.started_at)} · pages ${text(run.pages_seen)} · new findings ${text(run.findings_added)}</div>
      ${run.message ? `<div>${text(run.message)}</div>` : ""}
    </div>
  `).join("") || '<div class="subtle">The spider has not run for this company yet.</div>';

  $("aiRuns").innerHTML = (data.ai_runs || []).map((run) => `
    <div class="observation">
      <strong>${text(run.status)}</strong>
      <div class="subtle">
        ${text(run.model)} · ${text(run.started_at)} · pages ${text(run.pages_seen)} · candidates ${text(run.candidates_added)}
      </div>
      ${run.message ? `<div>${text(run.message)}</div>` : ""}
    </div>
  `).join("") || '<div class="subtle">AI extraction has not run for this company yet.</div>';

  $("observations").innerHTML = data.observations.slice(0, 80).map((item) => `
    <div class="observation">
      <strong>${text(item.field_name)}</strong>: ${text(item.field_value)}
      <div class="subtle">${text(item.source)} · confidence ${text(item.confidence)} · ${text(item.observed_at)}</div>
    </div>
  `).join("") || '<div class="subtle">No source observations yet.</div>';
}

function renderIntel(item) {
  const meta = INTEL_TYPE_META[item.intel_type] || { label: item.intel_type.replaceAll("_", " "), cls: "type-page" };
  const relevancePct = Math.min(100, item.relevance_score);
  const isHigh = item.relevance_score >= 70;
  const dateStr = relativeDate(item.published_at || item.discovered_at);
  return `
    <div class="intel-card${isHigh ? " high-relevance" : ""}">
      <div class="intel-card-header">
        <span class="intel-type-badge ${meta.cls}">${text(meta.label)}</span>
        <span class="intel-relevance-score">relevance ${text(item.relevance_score)}</span>
      </div>
      <div class="intel-relevance-bar"><div class="intel-relevance-fill" style="width:${Number.isFinite(relevancePct) ? relevancePct : 0}%"></div></div>
      <h3>${text(item.title)}</h3>
      ${item.summary ? `<p class="intel-summary">${text(item.summary)}</p>` : ""}
      <div class="sales-use">${text(item.sales_use, "Review for sales context.")}</div>
      <div class="intel-card-footer">
        <span class="subtle">${text(dateStr, "")}</span>
        ${item.url ? `<a href="${urlAttr(item.url)}" target="_blank" rel="noreferrer">Source &rarr;</a>` : ""}
      </div>
    </div>
  `;
}

function renderIntelSection(intel, filter) {
  const filtered = filter === "all" ? intel : intel.filter((i) => i.intel_type === filter);
  const label = filter === "all" ? "" : ((INTEL_TYPE_META[filter] || {}).label || filter.replaceAll("_", " ")) + " ";
  $("intelList").innerHTML = filtered.length
    ? filtered.map(renderIntel).join("")
    : `<div class="empty">No ${text(label, "")}intelligence items.</div>`;
}

function renderIntelTabs(intel) {
  const types = [...new Set(intel.map((i) => i.intel_type))];
  $("intelTabs").innerHTML = ["all", ...types].map((t) => {
    const meta = INTEL_TYPE_META[t] || { label: t.replaceAll("_", " ") };
    const label = t === "all" ? "All" : meta.label;
    const count = t === "all" ? intel.length : intel.filter((i) => i.intel_type === t).length;
    return `<button class="intel-tab${t === "all" ? " active" : ""}" data-type="${escapeAttr(t)}">${text(label)} <span class="intel-count">${text(count)}</span></button>`;
  }).join("");

  $("intelTabs").querySelectorAll(".intel-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      $("intelTabs").querySelectorAll(".intel-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      renderIntelSection(intelData, tab.dataset.type);
    });
  });
}

function verificationLabel(item) {
  if (item.status === "verified_absent") return "Verified absent";
  if (item.status === "verified") return `Verified${item.field_value ? ` (${text(item.field_value)})` : ""}`;
  if (item.status === "unverified") return `Not verified${item.field_value ? ` (${text(item.field_value)})` : ""}`;
  return text(item.status);
}

function marketingOutlook(score) {
  if (score >= 85) return "Ready for segmented, personalized multi-channel campaigns";
  if (score >= 70) return "Ready with light enrichment";
  if (score >= 55) return "Usable, but campaign personalization is limited";
  if (score >= 40) return "Needs enrichment before modern campaigns";
  return "Not campaign-ready";
}

function startEdit(el, companyId) {
  if (el.dataset.editing) return;
  el.dataset.editing = "1";

  const raw = el.dataset.raw || "";
  const table = el.dataset.table;
  const field = el.dataset.field;
  const execId = el.dataset.execId;
  const isMultiline = el.classList.contains("editable-text");

  const isBool = field === "paint_unlikely";
  const input = isBool
    ? document.createElement("select")
    : isMultiline
    ? document.createElement("textarea")
    : document.createElement("input");
  input.className = isMultiline ? "edit-input edit-textarea" : "edit-input";
  if (isBool) {
    input.innerHTML = `<option value="0">No</option><option value="1">Unlikely</option>`;
    input.value = raw === "1" ? "1" : "0";
  } else if (!isMultiline) {
    input.type = ["employee_count", "annual_revenue", "year_established"].includes(field) ? "number" : "text";
    input.value = raw;
  } else {
    input.rows = 6;
    input.value = raw;
  }

  const actions = document.createElement("div");
  actions.className = "edit-actions";

  const save = document.createElement("button");
  save.className = "edit-save";
  save.textContent = "Save";

  const cancel = document.createElement("button");
  cancel.className = "edit-cancel";
  cancel.textContent = "Cancel";

  actions.appendChild(save);
  actions.appendChild(cancel);

  const originalHTML = el.innerHTML;
  const originalTitle = el.title || "";
  el.innerHTML = "";
  el.title = "";
  el.appendChild(input);
  el.appendChild(actions);
  input.focus();
  if (!isMultiline && !isBool) input.select();

  async function doSave() {
    const value = isBool ? input.value : (input.value.trim() || null);
    save.disabled = true;
    save.textContent = "Saving…";

    const url = execId ? `/api/executives/${execId}` : `/api/companies/${companyId}`;
    const body = execId ? { field, value } : { table, field, value };

    try {
      const res = await fetch(url, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();

      if (!res.ok || data.error) {
        save.disabled = false;
        save.textContent = "Save";
        cancel.textContent = `Error: ${data.message || "save failed"} — cancel`;
        return;
      }

      el.dataset.raw = value || "";
      delete el.dataset.editing;
      el.title = originalTitle;

      if (isMultiline) {
        el.innerHTML = (value ? `<p>${text(value)}</p>` : '<div class="subtle">Click to add a company description.</div>') +
          '<span class="edit-hint">Click to edit</span>';
      } else {
        el.innerHTML = formatFieldValue(field, value);
      }
    } catch {
      save.disabled = false;
      save.textContent = "Save";
    }
  }

  function doCancel() {
    el.innerHTML = originalHTML;
    el.title = originalTitle;
    delete el.dataset.editing;
  }

  save.addEventListener("click", doSave);
  cancel.addEventListener("click", doCancel);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") doCancel();
    if (e.key === "Enter" && !isMultiline) doSave();
  });
}

async function runSpider() {
  const id = companyIdFromPath();
  if (!id) return;
  const btn = $("spiderBtn");
  const statusEl = $("spiderJobStatus");

  btn.disabled = true;
  btn.textContent = "Starting…";
  statusEl.hidden = false;
  statusEl.className = "import-status";
  statusEl.textContent = "Starting spider…";

  try {
    const res = await fetch("/api/spider", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ company_id: id, max_pages: 8 }),
    });
    const data = await res.json();
    if (!res.ok) {
      statusEl.className = "import-status error";
      statusEl.textContent = data.message || "Failed to start spider.";
      btn.disabled = false;
      btn.textContent = "Run Spider";
      return;
    }
    pollSpiderJob(data.job_id);
  } catch {
    statusEl.className = "import-status error";
    statusEl.textContent = "Network error starting spider.";
    btn.disabled = false;
    btn.textContent = "Run Spider";
  }
}

async function pollSpiderJob(jobId) {
  const btn = $("spiderBtn");
  const statusEl = $("spiderJobStatus");

  try {
    const res = await fetch(`/api/jobs/${jobId}`);
    const job = await res.json();

    if (job.status === "running") {
      const count = job.total ? `${job.current} / ${job.total}` : "…";
      statusEl.textContent = `Running · ${count} · ${job.message || ""}`;
      window.setTimeout(() => pollSpiderJob(jobId), 1500);
      return;
    }

    if (job.status === "completed") {
      statusEl.className = "import-status success";
      const r = job.result || {};
      statusEl.textContent = `Done · ${r.pages_seen ?? 0} pages · ${r.findings_added ?? 0} new findings`;
      // Refresh the Spider Runs section without a full page reload
      const id = companyIdFromPath();
      const profileRes = await fetch(`/api/companies/${id}`);
      const profileData = await profileRes.json();
      if (!profileData.error) {
        $("spiderRuns").innerHTML = profileData.spider_runs.map((run) => `
          <div class="observation">
            <strong>${text(run.status)}</strong>
            <div class="subtle">${text(run.started_at)} · pages ${text(run.pages_seen)} · new findings ${text(run.findings_added)}</div>
            ${run.message ? `<div>${text(run.message)}</div>` : ""}
          </div>
        `).join("") || '<div class="subtle">The spider has not run for this company yet.</div>';
      }
    } else {
      statusEl.className = "import-status error";
      statusEl.textContent = `Failed · ${job.error || job.message || "unknown error"}`;
    }
  } catch {
    statusEl.className = "import-status error";
    statusEl.textContent = "Lost connection while polling spider job.";
  }

  btn.disabled = false;
  btn.textContent = "Run Spider";
}

document.addEventListener("click", (e) => {
  if (e.target.closest("a") || e.target.closest("input") || e.target.closest("textarea")) return;
  if (e.target.closest("#spiderBtn")) {
    runSpider();
    return;
  }
  if (e.target.closest("button")) return;
  const el = e.target.closest(".editable-value, .editable-text");
  if (el && !el.dataset.editing) startEdit(el, companyIdFromPath());
});

loadProfile();
