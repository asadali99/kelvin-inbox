import { classify, mask, references } from './policy.js';

const localDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Kolkata' });
const day = (stamp) => localDate.format(new Date(stamp));
const priorities = ['escalate', 'manual', 'draft', 'other'];
const priority = (item) => (item.topic === 'Product safety' ? -1 : priorities.indexOf(item.route));

function draftFor(ticket, hinglish, exportedAt) {
  const asOf =
    new Date(exportedAt).toLocaleString('en-GB', {
      timeZone: 'Asia/Kolkata',
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    }) + ' IST';
  const ref = ticket.ticket;
  let detail;
  if (ticket.status === 'scheduled') {
    const date = new Date(ticket.visit_date).toLocaleDateString('en-GB', {
      timeZone: 'UTC',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    });
    const [start, end] = ticket.slot.split('-');
    detail = hinglish
      ? `${ref} ke liye visit ${date} ko ${start} se ${end} IST ke beech scheduled hai. Yeh time slot hai, exact arrival time nahi.`
      : `your visit for ${ref} is scheduled for ${date} between ${start} and ${end} IST. This is a visit window, so the exact arrival time may vary.`;
  } else if (ticket.status === 'awaiting_part') {
    detail = hinglish
      ? `${ref} ke liye part ka intezaar hai. Abhi visit ki date tay nahi hui hai.`
      : `${ref} is waiting for a part. There is no visit date on record yet.`;
  } else {
    detail = hinglish
      ? `${ref} ke liye abhi technician assign nahi hua hai. Visit ka time abhi tay nahi hua hai.`
      : `a technician has yet to be assigned to ${ref}. There is no visit time on record yet.`;
  }
  return hinglish
    ? `Namaste,\n\n${asOf} ke update ke mutabik, ${detail}\n\nKelvin Home Appliances`
    : `Hello,\n\nAccording to our records as of ${asOf}, ${detail}\n\nKelvin Home Appliances`;
}

function assess(message, index, exportedAt) {
  const { id, received, subject, body } = message;
  if (!id || typeof subject !== 'string' || !body?.trim()) throw Error('Invalid message: ' + id);
  const text = subject + '\n' + body;
  const { ids, order } = references(text);
  const ref = ids.length === 1 && /^SR-\d{5}$/.test(ids[0]) ? ids[0] : null;
  const ticket = index.get(ref) ?? null;
  const [route, topic, owner, reason, action] = classify(
    text,
    ids,
    order,
    ticket,
    day(received),
    day(exportedAt),
  );
  const hinglish = /\b(kab|aayega|batao|hoga|mera)\b/i.test(text);
  return {
    id,
    received,
    subject: mask(subject),
    body: mask(body),
    ref,
    order,
    ticket,
    route,
    topic,
    owner,
    reason,
    action,
    hinglish,
  };
}

// Same reference suggests related mail. It does not establish sender identity.
function combine(items, exportedAt) {
  const latest = items.at(-1);
  const strongest = items.reduce((a, b) => (priority(a) < priority(b) ? a : b));
  const { ref, ticket, order } = strongest;
  let { route, topic, owner, reason, action } = strongest;
  if (
    items.some((i) => i.route === 'other') &&
    items.some((i) => i.route !== 'other') &&
    route !== 'escalate'
  ) {
    route = 'manual';
    topic = 'Mixed requests';
    owner = 'Service desk';
    reason = 'Related messages may have different purposes.';
    action = 'Check senders and separate unrelated requests before replying.';
  }
  const draft = route === 'draft' ? draftFor(ticket, latest.hinglish, exportedAt) : null;
  return {
    id: latest.id,
    ref,
    order,
    route,
    topic,
    owner,
    reason,
    action,
    ticket,
    draft,
    messages: items.map(({ id, received, subject, body, topic, route: initialRoute }) => ({
      id,
      received,
      subject,
      body,
      topic,
      initialRoute,
      disposition: id === latest.id ? route : 'linked',
      reviewWith: latest.id,
    })),
  };
}

export function triage({ inbox, open_tickets_export: { tickets, exported_at } }) {
  const index = new Map();
  for (const ticket of tickets) {
    index.set(ticket.ticket, index.has(ticket.ticket) ? null : ticket);
  }
  const groups = new Map();
  const seen = new Set();
  for (const message of [...inbox].sort((a, b) => Date.parse(a.received) - Date.parse(b.received))) {
    if (seen.has(message.id)) throw Error('Duplicate message ID: ' + message.id);
    seen.add(message.id);
    const item = assess(message, index, exported_at);
    const key = item.ref ?? 'message:' + item.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const cases = [...groups.values()].map((items) => combine(items, exported_at));
  cases.sort((a, b) => priority(a) - priority(b));
  return { exportedAt: exported_at, messageCount: seen.size, cases };
}
