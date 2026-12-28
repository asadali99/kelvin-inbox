// Order matters. A ticket match can never override a safety or privacy flag.
const rules = [
  [
    /\b(burn(?:t|ing)?|smoke|fire|spark\w*|electric shock|gas leak|unsafe|safe to use|injur\w*)\b/i,
    'escalate',
    'Product safety',
    'Safety lead',
    'Possible risk of injury or damage. A service record cannot establish whether an appliance is safe.',
    'Call the on-duty safety lead now. Use the approved incident procedure and track the handoff until acknowledged.',
  ],
  [
    /\b(aadha+a?r|aadhar|passport|pan card|identity document|bank details|otp)\b|\b\d{4}[- ]?\d{4}[- ]?\d{4}\b/i,
    'escalate',
    'Sensitive data',
    'Privacy lead',
    'This message may contain an identity number or restricted information.',
    'Restrict access to the original. Check document handling with the privacy lead before continuing the claim. Do not forward attachments.',
  ],
  [
    /\b(rude|cash|bribe|harass\w*|misconduct|behaviou?r|fraud)\b/i,
    'escalate',
    'Staff conduct',
    'Service manager',
    'The customer reports a conduct or payment concern. Ticket closure does not resolve the allegation.',
    'Preserve the complaint for a manager. Check the visit record and payment policy before contacting the customer.',
  ],
  [
    /\b(consumer forum|legal|court|third visit|leak\w* again|complaint|lawyer|sue)\b/i,
    'escalate',
    'Service complaint',
    'Service manager',
    'The customer reports a repeat failure or formal dispute.',
    'Review the repair history and arrange a manager callback through a verified contact. Check whether the case needs reopening.',
  ],
  [
    /\b(cancel\w*|reschedul\w*|postpone|change (?:my |the )?(?:date|slot|visit))\b/i,
    'manual',
    'Booking change',
    'Dispatch',
    'The customer wants a change to a booking. The export is read-only.',
    'Verify ownership, check the live booking and record the requested change before confirming anything.',
  ],
  [
    /\b(refund\w*|money back|reimbursement|chargeback)\b/i,
    'manual',
    'Refund',
    'Returns team',
    'Service tickets contain no return or payment history.',
    'Verify the order and pickup in the returns system. Check the payment ledger before quoting a refund date.',
  ],
  [
    /\b(payment reminder|arrange payment|accounts payable|invoice .{0,25}overdue)\b/i,
    'other',
    'Supplier invoice',
    'Accounts payable',
    'This appears to be a supplier payment request.',
    'Route to accounts payable for vendor verification. Keep it out of the customer reply queue.',
  ],
  [
    /\b(partnership|sales demo|our platform|cut your ticket volume)\b/i,
    'other',
    'Sales outreach',
    'Office admin',
    'This looks like a sales pitch rather than a service request.',
    'Check the sender and archive or forward internally under the vendor policy.',
  ],
  [
    /\b(install\w*|new booking|book a service)\b/i,
    'manual',
    'New booking',
    'Service desk',
    'Booking requirements and installation coverage are missing from this export.',
    'Check the approved booking process and eligibility for the purchase channel. Give the customer the verified next step.',
  ],
  [
    /\b(technician (?:is )?late|nobody|no[- ]show|still waiting|disappointed|missed visit)\b/i,
    'manual',
    'Visit follow-up',
    'Dispatch',
    'The customer is waiting for an update. A booked slot does not show technician location or arrival.',
    'Check with dispatch for the latest visit status. Verify the sender and provide one coordinated update.',
  ],
];

export function mask(value) {
  return value
    .replace(/\b\d{4}[- ]?\d{4}[- ]?\d{4}\b/g, '[ID removed]')
    .replace(/(?:\+?91[ -]?)?\b\d{5}[ -]?\d{5}\b/g, '[phone removed]')
    .replace(/[\w.+-]+@[\w.-]+\.\w+/g, '[email removed]');
}

export function references(text) {
  const tokens = [...text.matchAll(/\bSR[\s-]*([0-9][\w-]*)/gi)];
  const ids = [...new Set(tokens.map((match) => 'SR-' + match[1]))];
  return { ids, order: text.match(/\bKH-\d+\b/i)?.[0].toUpperCase() ?? null };
}

// Deliberately small vocabulary for the pilot. Unfamiliar wording goes to a reader.
const routineWords = new Set(
  (
    'a an the is are it be has have been will would do does can could to for of my me you us i we ' +
    'please pls hi hello thanks thank sir kindly dear team any on or not when where what which ' +
    'status update tell share get give need confirm confirmed scheduled schedule date slot time ' +
    'tomorrow today service request ticket visit technician happen repair appointment booked ' +
    'ac fridge washing machine microwave purifier dishwasher refrigerator leave take from work again ' +
    'bhaiya mera ka hai kab aayega ayega hoga batao kal se wait kar rahe hain'
  ).split(' '),
);

function routineStatus(text) {
  if (!/\b(status|update|when|kab|scheduled|confirm(?:ed)?|service date|tomorrow)\b/i.test(text))
    return false;
  const words = text
    .toLowerCase()
    .replace(/\bsr[\s-]*\d{5}\b/g, '')
    .match(/[\p{L}\p{N}]+/gu);
  return words?.every((word) => routineWords.has(word));
}

export function classify(text, ids, order, ticket, receivedDay, exportDay) {
  const match = rules.find(([pattern]) => pattern.test(text));
  if (match) return match.slice(1);

  const lookup = (label, reason, action) => ['manual', label, 'Service desk', reason, action];
  if (ids.length !== 1 || !/^SR-\d{5}$/.test(ids[0]) || order) {
    return lookup(
      'Check reference',
      'There is no single complete service reference.',
      'Ask for the full service ticket number or clarify which request this concerns. Never guess a nearby match.',
    );
  }
  if (!ticket) {
    return lookup(
      'No ticket match',
      'The exact reference is missing or duplicated in the export.',
      'Check the live system using the full reference. Do not assume the ticket does not exist.',
    );
  }
  if (ticket.status === 'closed') {
    return lookup(
      'Closed ticket',
      'The export marks this ticket closed.',
      'Confirm the resolution with the service team and check whether further help is needed.',
    );
  }
  if (!routineStatus(text)) {
    return lookup(
      'Check request',
      'This is not clearly a routine status question.',
      'Read the full message and check the appropriate policy before responding.',
    );
  }
  if (receivedDay !== exportDay) {
    return lookup(
      'Check snapshot',
      'The ticket export and message are from different days.',
      'Refresh the ticket in the live system before drafting.',
    );
  }
  if (ticket.status === 'scheduled' && ticket.visit_date && ticket.visit_date <= receivedDay) {
    return [
      'manual',
      'Visit follow-up',
      'Dispatch',
      'A same-day or past slot is not a live arrival estimate.',
      'Check with dispatch for current visit status before replying.',
    ];
  }
  const validSlot = /^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$/;
  const { status, visit_date: date, slot } = ticket;
  const scheduled =
    status === 'scheduled' &&
    /^\d{4}-\d\d-\d\d$/.test(date) &&
    !Number.isNaN(Date.parse(date)) &&
    new Date(date).toISOString().startsWith(date) &&
    validSlot.test(slot) &&
    slot.slice(0, 5) < slot.slice(6);
  const pending = ['unassigned', 'awaiting_part'].includes(status) && date === null && slot === null;
  if (!scheduled && !pending) {
    return lookup(
      'Check ticket details',
      'The ticket status or schedule cannot support a template.',
      'Review the live service record for missing or conflicting details.',
    );
  }
  return [
    'draft',
    scheduled ? 'Visit schedule' : 'Service status',
    'Service desk',
    'A routine status question matches one service record. The draft uses only the exported booking details.',
    'Verify the sender owns the ticket and refresh its status before using this draft.',
  ];
}
