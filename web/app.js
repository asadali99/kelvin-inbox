/**
 * Browser-only review queue. The server supplies read-only snapshots.
 * Decisions stay in this browser and are included alongside suggestions on export.
 */
const paths = {
  shield: 'M12 3 4 6v6q0 6 8 10 8-4 8-10V6z M8.5 12l2.5 2.5 5-5',
  download: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  search: 'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0ZM15.5 15.5 21 21',
  filter: 'M3 7h5m4 0h9M3 17h9m4 0h5M8 5h4v4H8zM12 15h4v4h-4z',
  all: 'M3 14 6 5h12l3 9v5H3zM3 14h5l1.5 2h5l1.5-2h5',
  escalate:
    'M10.2 4.7a2.1 2.1 0 0 1 3.6 0l8 13.4q1 2.2-1.7 2.2H3.9q-2.7 0-1.7-2.2zM12 9v4.5m0 3.5h.01',
  manual: 'M15.5 7.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0ZM5 20a7 6 0 0 1 14 0',
  draft: 'M3 21h5L21 8l-5-5L3 16zM13 6l5 5',
  other: 'M4 5h10v10H4zM10 19h10V9M7 10h4',
  check: 'm4 12 5 5L20 6',
  left: 'm15 6-6 6 6 6',
  right: 'm9 6 6 6-6 6',
  mail: 'M3 5h18v14H3zM3 6l9 7 9-7',
  calendar: 'M4 5h16v16H4zM8 3v4m8-4v4M4 10h16',
  ticket: 'M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4zM15 8v1m0 3v1m0 3v1',
  undo: 'M9 5 3 11l6 6M4 11h10a6 6 0 0 1 6 6v2',
};
const icon = (name) =>
  `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
const $ = (selector) => document.querySelector(selector);
// Treat email content, model text and human corrections as untrusted markup.
const escape = (value) =>
  String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
const labels = {
  all: 'All cases',
  escalate: 'Escalations',
  manual: 'Manual review',
  draft: 'Drafts',
  other: 'Other',
};
const badges = { escalate: 'Escalate', manual: 'Manual', draft: 'Draft', other: 'Other' };
const badge = (route, priority) =>
  `<span class="badge ${route}">${icon(route)}${badges[route]}${priority === 'urgent' ? ' now' : ''}</span>`;

// The display mode must not change the storage key for an identical report.
const { savedRun, ...report } = await fetch('/queue.json').then((r) => r.json());
const { brand, cases, timeZone, zoneLabel } = report;
const sandbox = report.mode === 'sandbox';
const deliveryLabels = {
  sent: sandbox ? 'Local outbox' : 'Sent via SMTP',
  held: 'Held for review',
  preview: 'Preview only',
  pending: 'Check delivery',
  uncertain: 'Check delivery',
};
if (report.mailbox) {
  const mode = sandbox ? 'Sandbox' : report.autoReply ? 'Live · Auto-reply' : 'Live · Preview';
  $('.mode').textContent = mode;
  $('#status').querySelector('[value="open"]').textContent = 'Needs attention';
  $('#status').add(new Option(deliveryLabels.sent, 'sent'));
}
document.title = `Inbox review · ${brand}`;
$('#monogram').textContent = Array.from(brand)[0].toUpperCase();
$('#brand').textContent = brand;
const clock = new Intl.DateTimeFormat('en-GB', { timeZone, hour: '2-digit', minute: '2-digit' });
const time = (stamp) => clock.format(new Date(stamp));
const date = (stamp, zone = timeZone) =>
  new Date(stamp).toLocaleDateString('en-GB', {
    timeZone: zone,
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
const hash = await crypto.subtle.digest(
  'SHA-256',
  new TextEncoder().encode(JSON.stringify(report)),
);
// Connected queues grow over time. Scope their corrections to the mailbox and stable email IDs.
const storageKey =
  'inbox-reviews:' + (report.mailbox || Array.from(new Uint8Array(hash)).join('-'));
let reviews = new Map(JSON.parse(localStorage.getItem(storageKey) || '[]'));
let filter = 'all',
  selected = cases[0]?.id,
  editing = false,
  toastTimer;
const routeFor = (c) => reviews.get(c.id)?.route ?? c.route;
/** Apply the selected route, completion state and search to the current work list. */
const visible = () => {
  const q = $('#search').value.trim().toLowerCase();
  const state = $('#status').value;
  return cases.filter(
    (c) =>
      (filter === 'all' || routeFor(c) === filter) &&
      (state === 'all' ||
        (state === 'sent' && c.delivery === 'sent') ||
        (state === 'open' && c.delivery !== 'sent' && !reviews.has(c.id)) ||
        (state === 'done' && reviews.has(c.id))) &&
      [
        c.ref,
        c.order,
        c.topic,
        c.owner,
        reviews.get(c.id)?.owner,
        ...c.messages.flatMap((m) => [m.subject, m.body, m.id]),
      ]
        .join(' ')
        .toLowerCase()
        .includes(q),
  );
};

function toast(message) {
  $('#toast').textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($('#toast').textContent = ''), 3500);
}

/** Commit the view change only after local storage succeeds. A null decision reopens the case. */
function save(id, decision) {
  const next = new Map(reviews);
  if (decision) next.set(id, decision);
  else next.delete(id);
  try {
    localStorage.setItem(storageKey, JSON.stringify([...next]));
  } catch {
    toast('Could not save. Check browser storage.');
    return;
  }
  reviews = next;
  editing = false;
  toast(decision ? 'Review saved locally. Nothing sent.' : 'Case reopened.');
  render();
}

/** Keep the original subject visible while showing the most recent contact time. */
function row(c) {
  const message = c.messages.at(-1);
  const count = c.messages.length;
  return `<button class="row" data-id="${escape(c.id)}" aria-pressed="${selected === c.id}">
    <span class="line"><strong>${escape(c.messages[0].subject)}</strong>
    ${count > 1 ? `<small>${count}</small>` : ''}
    <time>${time(message.received)}</time></span>
    <span class="line">${badge(routeFor(c), c.priority)}<span class="topic">${escape(c.topic)}</span>
    ${reviews.has(c.id) ? '<span class="done" title="Reviewed">' + icon('check') + ' Reviewed</span>' : ''}</span>
    ${c.delivery ? '<span class="delivery">' + deliveryLabels[c.delivery] + '</span>' : ''}
  </button>`;
}

function schedule(ticket) {
  if (ticket.validSchedule) {
    // Preserve the recorded calendar date across browser time zones.
    return `<span>${date(ticket.visit_date, 'UTC')} · ${escape(ticket.slot)} ${escape(zoneLabel)}</span>`;
  }
  return ticket.status === 'scheduled' || ticket.visit_date || ticket.slot
    ? '<span>Check schedule</span>'
    : '';
}

/** Distinguish a unique ticket match, an unavailable order and a missing record. */
function evidence(c) {
  const ticket = c.ticket;
  if (!ticket && !c.ref && !c.order) return '';
  const status = ticket?.status?.replaceAll('_', ' ') || 'Status unavailable';
  return `<div class="ticket">
    ${icon('ticket')}<b>${escape(c.ref || c.order)}</b>
    ${
      ticket
        ? `${ticket.product ? '<span>' + escape(ticket.product) + '</span>' : ''}<span>${escape(status)}</span>
    ${schedule(ticket)}
    <small>${c.checkedAt ? 'Checked ' + date(c.checkedAt) + ' · ' + time(c.checkedAt) : 'Exported ' + time(c.exportedAt || report.exportedAt)} ${escape(zoneLabel)}</small>`
        : c.order
          ? 'Order data unavailable'
          : report.mailbox
            ? 'No verified booking'
            : 'No unique match'
    }</div>`;
}

/** Offer draft editing only when the server released a draft for this case. */
function reviewForm(c, previous) {
  const routes = Object.keys(badges).filter((r) => r !== 'draft' || c.draft);
  return `<form id="correction">
    <div class="fields">
      <label>Route<select name="route">${routes
        .map(
          (r) =>
            `<option value="${r}" ${r === routeFor(c) ? 'selected' : ''}>${labels[r]}</option>`,
        )
        .join('')}</select></label>
      <label>Owner<input name="owner" required maxlength="70" value="${escape(previous?.owner ?? c.owner)}"></label>
    </div>
    ${c.draft ? `<label id="draftField">Reply draft<textarea name="draft" rows="6">${escape(previous?.draft ?? c.draft)}</textarea></label>` : ''}
    <label>Review note<input name="note" maxlength="300" placeholder="Reason for correction or handoff" value="${escape(previous?.note || '')}"></label>
    <div class="buttons"><button type="button" id="cancel">Cancel</button>
    <button class="primary">${icon('check')}Save review</button></div>
  </form>`;
}

/** Show the original recommendation together with any reviewer correction. */
function detail(c, position, length) {
  const reviewed = reviews.get(c.id);
  const route = routeFor(c);
  const grouped = c.messages.length > 1;
  const draft = reviewed ? reviewed.draft : c.draft;
  const delivered = c.delivery === 'sent';
  const uncertain = ['uncertain', 'pending'].includes(c.delivery);
  const note = uncertain
    ? 'Check the mailbox before replying. Automatic retries are blocked.'
    : c.deliveryReason;
  $('#detail').innerHTML = `
    <div class="toolbar">
      <button class="mobile" id="back">${icon('left')}Cases</button>
      ${badge(route, c.priority)}
      <span class="counter">${position + 1} of ${length}</span>
      <button id="prev" aria-label="Previous case" ${position === 0 ? 'disabled' : ''}>${icon('left')}</button>
      <button id="next" aria-label="Next case" ${position === length - 1 ? 'disabled' : ''}>${icon('right')}</button>
    </div>
    <div class="contents">
      <h2>${escape(c.messages[0].subject)}</h2>
      ${grouped ? (report.mailbox ? '<p class="warning">Grouped by sender and email thread.</p>' : '<p class="warning">Grouped by ticket number. Verify these messages are from the same customer.</p>') : ''}
      ${c.messages
        .map(
          (m, index) => `<div class="message">
        ${index > 0 ? '<strong>' + escape(m.subject) + '</strong>' : ''}
        <div class="meta">${icon('mail')}${escape(report.mailbox ? m.id.slice(0, 10) : m.id)} <span>·</span> ${date(m.received)} <span>·</span> ${time(m.received)} ${escape(zoneLabel)}</div>
        <p>${escape(m.body)}</p>
      </div>`,
        )
        .join('')}
      ${evidence(c)}
      ${c.delivery ? `<p class="${delivered ? 'reviewed' : 'warning'}"><strong>${deliveryLabels[c.delivery]}</strong>${note ? ' · ' + escape(note) : ''}</p>` : ''}
      ${c.blockedReason ? '<p class="warning"><strong>Draft withheld</strong> · ' + escape(c.blockedReason) + '</p>' : ''}
      <article class="${c.route}">
        <h3>${icon(c.route)}${escape(c.topic)} <span>${icon('manual')}${reviewed ? 'Suggested · ' : ''}${escape(c.owner)}</span></h3>
        <p>${escape(c.reason)}</p>
        ${delivered ? '' : '<h4>Next step</h4><p>' + escape(c.action) + '</p>'}
      </article>
      ${!editing && draft ? `<div class="reply"><h3>${icon('draft')}${delivered ? 'Outgoing reply' : 'Reply draft'}</h3><p>${escape(draft)}</p></div>` : ''}
      ${
        !editing && reviewed
          ? `<div class="reviewed">${icon('check')}Reviewed · ${badges[route]} · ${escape(reviewed.owner)}
        ${reviewed.note ? '<p>' + escape(reviewed.note) + '</p>' : ''}</div>`
          : ''
      }
      ${editing ? reviewForm(c, reviewed) : ''}
    </div>
    ${
      editing || delivered
        ? ''
        : `<footer>
      <span>${icon('shield')}${draft ? 'Draft only' : 'No reply drafted'}</span>
      <button id="edit">${icon('draft')}${reviewed ? 'Edit review' : draft ? 'Edit draft' : 'Edit routing'}</button>
      ${
        reviewed
          ? '<button id="reopen">' + icon('undo') + 'Reopen</button>'
          : '<button id="review" class="primary">' + icon('check') + 'Mark reviewed</button>'
      }
    </footer>`
    }`;

  bindCaseActions(c, position, reviewed);
}

/** Bind only the controls in the current view. Editing never changes the original case. */
function bindCaseActions(c, position, reviewed) {
  $('#back').onclick = () => document.body.classList.remove('show-detail');
  $('#prev').onclick = () => select(visible()[position - 1].id);
  $('#next').onclick = () => select(visible()[position + 1].id);
  if (c.delivery === 'sent') return;
  if (editing) {
    const form = $('#correction');
    const fields = form.elements;
    const update = () => {
      if (c.draft) $('#draftField').hidden = fields.route.value !== 'draft';
    };
    update();
    fields.route.onchange = update;
    $('#cancel').onclick = () => {
      editing = false;
      render();
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      const { route, owner, note, draft } = Object.fromEntries(new FormData(form));
      if (!owner.trim() || (route === 'draft' && !draft.trim()))
        return toast('Check the owner and draft.');
      if (route !== c.route && !note.trim())
        return toast('Add a note explaining the route change.');
      save(c.id, {
        route,
        owner: owner.trim(),
        note: note.trim(),
        draft: route === 'draft' ? draft.trim() : null,
      });
    };
    form.scrollIntoView({ block: 'nearest' });
  } else {
    $('#edit').onclick = () => {
      editing = true;
      render();
    };
    if (reviewed) {
      $('#reopen').onclick = () => save(c.id, null);
    } else {
      const { route, owner, draft } = c;
      $('#review').onclick = () => save(c.id, { route, owner, draft, note: '' });
    }
  }
}

/** Open a case and keep the corresponding list row in view when navigating. */
function select(id) {
  selected = id;
  editing = false;
  document.body.classList.add('show-detail');
  render();
  $('#detail').scrollTop = 0;
  $('#list [aria-pressed=true]')?.scrollIntoView({ block: 'nearest' });
}

/** Recompute counts and selection after a filter, navigation or review change. */
function render() {
  const done = cases.filter((c) => reviews.has(c.id) || c.delivery === 'sent').length;
  $('#progress').innerHTML =
    `<div><b>${done} of ${cases.length}</b> ${report.mailbox ? 'handled' : 'reviewed'}</div><progress value="${done}" max="${cases.length || 1}"></progress>`;
  $('#filters').innerHTML = Object.entries(labels)
    .map(
      ([key, label]) =>
        `<button data-filter="${key}" aria-pressed="${filter === key}">${icon(key)}${label}
    <small>${cases.filter((c) => key === 'all' || routeFor(c) === key).length}</small></button>`,
    )
    .join('');
  const rows = visible();
  const current = rows.find((c) => c.id === selected) || rows[0];
  selected = current?.id;
  $('#list').innerHTML = rows.map(row).join('') || '<p class="empty">No matching cases</p>';
  if (current) detail(current, rows.indexOf(current), rows.length);
  else {
    $('#detail').innerHTML = '<p class="empty">Change the filter or search to see cases.</p>';
    document.body.classList.remove('show-detail');
  }
}

/** Return to the first matching case when the user changes a filter. */
function reset() {
  editing = false;
  selected = null;
  document.body.classList.remove('show-detail');
  render();
  $('#list').scrollTop = $('#detail').scrollTop = 0;
}

document.querySelectorAll('[data-icon]').forEach((el) => (el.outerHTML = icon(el.dataset.icon)));
function showSummary() {
  const { exportedAt, polledAt, messageCount, pollFailed } = report;
  const stamp = polledAt
    ? `${pollFailed ? 'Update failed · last success' : 'Last poll'} ${date(polledAt)} ${time(polledAt)} ${escape(zoneLabel)}`
    : date(exportedAt);
  $('#summary').innerHTML =
    `${icon('calendar')}${stamp} <span>·</span> ${messageCount} message${messageCount === 1 ? '' : 's'} <span>·</span> ${cases.length} case${cases.length === 1 ? '' : 's'}
  <span class="source">${savedRun ? 'Saved run · ' : ''}${escape(report.source)}</span>`;
}

/** Read the worker's latest snapshot without interrupting a correction in progress. */
async function refreshQueue() {
  if (editing) return;
  try {
    const next = await fetch('/queue.json').then((r) => r.json());
    if (editing || next.mailbox !== report.mailbox) return;
    const changed = JSON.stringify(next.cases) !== JSON.stringify(cases);
    if (changed) cases.splice(0, cases.length, ...next.cases);
    Object.assign(report, { pollFailed: false }, next, { cases });
    showSummary();
    if (changed) render();
  } catch {
    toast('Queue refresh failed. Showing the last successful review.');
  }
}
showSummary();
if (report.mailbox && !savedRun) setInterval(refreshQueue, 15000);
$('#filters').onclick = (event) => {
  const button = event.target.closest('button');
  if (button) {
    filter = button.dataset.filter;
    reset();
  }
};
$('#list').onclick = (event) => {
  const button = event.target.closest('button');
  if (button) select(button.dataset.id);
};
$('#search').oninput = reset;
$('#status').onchange = reset;

/** Download both decisions so the team can audit changes without overwriting the report. */
function exportReviews() {
  const output = cases.map((c) => ({ ...c, review: reviews.get(c.id) ?? null }));
  const url = URL.createObjectURL(
    new Blob([JSON.stringify({ ...report, cases: output }, null, 2)], { type: 'application/json' }),
  );
  const link = document.createElement('a');
  link.href = url;
  const slug = brand
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '-')
    .replace(/^-|-$/g, '');
  link.download = (slug || 'inbox') + '-reviews.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
$('#export').onclick = exportReviews;
render();
