/**
 * Jarvis: Gmail helper that runs in your own Google account (script.google.com).
 *
 * Every minute it does two things:
 *
 * 1. RELAY. Jarvis can't send emails with normal links: Gmail's sending tool wraps every
 *    link in an unsigned google.com/url redirect, which stops on a "Redirect Notice" page.
 *    So Jarvis saves each email as a draft whose subject starts with "[relay]" (or
 *    "[relay:THREAD_ID]" for a reply in that thread). This script turns each such draft
 *    back into real links, sends it to YOU ONLY under the sender name "Jarvis", labels it "Jarvis-sent" and deletes the
 *    draft. It never sends to anyone else, whatever the draft says. A draft tagged
 *    "[relay+resume]" (or "[relay+resume:THREAD_ID]") also gets your resume PDF attached:
 *    the newest email in Sent titled "Jarvis: resume file" that has Kyran_Lakhia_Resume.pdf.
 *    "+transcript" works the same way with "Jarvis: transcript file" and
 *    Kyran_Lakhia_Unofficial_Transcript.pdf; both can be combined ("[relay+resume+transcript]").
 *    Any attachments on the draft itself are passed through too. Drafts go out oldest first.
 *
 * 2. WATCH. It looks in your Sent folder for your replies to "Jarvis: N internship picks"
 *    emails and, for each new one, fires the Internship scan's API trigger. It sends only a
 *    wake-up note; Jarvis itself re-reads your Sent folder and decides what you approved,
 *    so nothing in this script can approve an application on its own. Emails this script
 *    relayed for Jarvis never count as your replies.
 *
 * Setup (once):
 *   1. script.google.com -> New project, paste this file, save.
 *   2. Editor -> Services (+) -> Gmail API -> Add (identifier "Gmail").
 *   3. Project Settings -> Script properties -> add:
 *        ROUTINE_URL   = the Internship scan's API trigger URL (ends in /routines/trig_...)
 *        ROUTINE_TOKEN = that trigger's token
 *   4. Run setup() once and allow the Gmail permissions it asks for.
 * To stop: run teardown(), or delete the project.
 */

const QUERY = 'in:sent subject:"internship picks for" newer_than:2d';
const RELAY_LABEL = 'Jarvis-sent';
const FILES = {
  resume:     { name: 'Kyran_Lakhia_Resume.pdf',                 subject: 'Jarvis: resume file' },
  transcript: { name: 'Kyran_Lakhia_Unofficial_Transcript.pdf',  subject: 'Jarvis: transcript file' }
};

function setup() {
  teardown();
  ScriptApp.newTrigger('checkReplies').timeBased().everyMinutes(1).create();
  // Mark replies that already exist as seen so setup doesn't fire for old ones.
  checkReplies(true);
}

function teardown() {
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'checkReplies')
    .forEach(t => ScriptApp.deleteTrigger(t));
}

function checkReplies(silent) {
  const props = PropertiesService.getScriptProperties();
  let seen = JSON.parse(props.getProperty('SEEN') || '[]');
  try {
    seen = seen.concat(relayDrafts());   // Jarvis's own emails are never your replies
  } catch (e) {
    console.error('Relay failed: ' + e);
  }
  const me = Session.getActiveUser().getEmail().toLowerCase();
  const fresh = [];
  GmailApp.search(QUERY, 0, 20).forEach(thread => {
    thread.getMessages().forEach(m => {
      const id = m.getId();
      if (seen.includes(id)) return;
      if (m.isDraft()) return;
      if (!m.getFrom().toLowerCase().includes(me)) return;   // only messages you sent
      if (!/^re:/i.test(m.getSubject())) return;              // only replies, not the picks email itself
      if (m.getHeader('X-Jarvis') === 'relay') { seen.push(id); return; }  // sent by Jarvis
      fresh.push(id);
    });
  });
  if (fresh.length && silent !== true) fire(props, fresh.length);
  props.setProperty('SEEN', JSON.stringify(seen.concat(fresh).slice(-300)));
}

// ---- Relay -------------------------------------------------------------------------------

function relayDrafts() {
  const me = Session.getActiveUser().getEmail().toLowerCase();
  const sent = [];
  GmailApp.getDrafts()
    .map(d => ({ d: d, m: d.getMessage() }))
    .sort((a, b) => a.m.getDate() - b.m.getDate())            // oldest first, so replies arrive in order
    .forEach(({ d, m }) => {
    const tag = (m.getSubject() || '').match(/^\[relay((?:\+(?:resume|transcript))*)(?::([0-9a-f]+))?\]\s*/i);
    if (!tag) return;                                          // not a Jarvis draft
    const to = (m.getTo() || '').toLowerCase();
    if (to.split(',').length !== 1 || !to.includes(me) || m.getCc() || m.getBcc()) return;  // only to you
    const subject = m.getSubject().slice(tag[0].length);
    const html = unwrap(m.getBody());
    const text = unwrap(m.getPlainBody());
    const files = m.getAttachments({ includeInlineImages: false });
    const wanted = (tag[1] || '').toLowerCase().split('+').filter(Boolean);
    for (const key of wanted) {
      const blob = storedFile(FILES[key]);
      if (!blob) return;                                       // stored file missing: leave the draft
      if (!files.some(f => f.getName() === FILES[key].name)) files.push(blob);
    }
    let threadId = tag[2] || null, inReplyTo = '';
    if (threadId) {
      try {
        const msgs = GmailApp.getThreadById(threadId).getMessages().filter(x => !x.isDraft());
        inReplyTo = msgs[msgs.length - 1].getHeader('Message-ID') || '';
      } catch (e) {
        threadId = null;                                       // thread gone: send as a new email
      }
    }
    const raw = mime(me, subject, text, html, inReplyTo, files);
    const body = { raw: Utilities.base64EncodeWebSafe(raw, Utilities.Charset.UTF_8) };
    if (threadId) body.threadId = threadId;
    const res = Gmail.Users.Messages.send(body, 'me');
    Gmail.Users.Messages.modify({ addLabelIds: [labelId()] }, 'me', res.id);
    d.deleteDraft();
    sent.push(res.id);
  });
  return sent;
}

// Turn Gmail's https://www.google.com/url?q=REAL&source=gmail&ust=...&sa=E back into REAL.
function unwrap(s) {
  return (s || '').replace(
    /https:\/\/www\.google\.com\/url\?q=(.*?)(?:&amp;|&)source=gmail(?:&amp;|&)ust=\d+(?:&amp;|&)sa=E/g,
    (all, q) => {
      let url = q.replace(/&amp;/g, '&');
      if (/^https?%3A/i.test(url)) { try { url = decodeURIComponent(url); } catch (e) {} }
      return /^https?:\/\//i.test(url) ? url.replace(/&/g, '&amp;') : all;
    });
}

function mime(me, subject, text, html, inReplyTo, files) {
  const b = 'jarvis_' + Date.now(), mixed = 'jarvismix_' + Date.now();
  const enc = s => Utilities.base64Encode(s, Utilities.Charset.UTF_8).replace(/.{76}/g, '$&\r\n');
  // Plain text has no HTML escaping; undo the &amp; that unwrap() added for the HTML part.
  const plain = text.replace(/&amp;/g, '&');
  const lines = [
    'From: "Jarvis" <' + me + '>', 'To: ' + me,
    'Subject: =?UTF-8?B?' + Utilities.base64Encode(subject, Utilities.Charset.UTF_8) + '?=',
    'MIME-Version: 1.0', 'X-Jarvis: relay'];
  if (inReplyTo) lines.push('In-Reply-To: ' + inReplyTo, 'References: ' + inReplyTo);
  if (files && files.length) lines.push('Content-Type: multipart/mixed; boundary="' + mixed + '"', '', '--' + mixed);
  lines.push('Content-Type: multipart/alternative; boundary="' + b + '"', '',
    '--' + b, 'Content-Type: text/plain; charset=UTF-8', 'Content-Transfer-Encoding: base64', '', enc(plain),
    '--' + b, 'Content-Type: text/html; charset=UTF-8', 'Content-Transfer-Encoding: base64', '', enc(html),
    '--' + b + '--', '');
  (files || []).forEach(f => {
    const name = f.getName().replace(/[\r\n"]/g, '');
    lines.push('--' + mixed,
      'Content-Type: ' + (f.getContentType() || 'application/octet-stream') + '; name="' + name + '"',
      'Content-Disposition: attachment; filename="' + name + '"',
      'Content-Transfer-Encoding: base64', '',
      Utilities.base64Encode(f.getBytes()).replace(/.{76}/g, '$&\r\n'), '');
  });
  if (files && files.length) lines.push('--' + mixed + '--', '');
  return lines.join('\r\n');
}

// A stored PDF from the newest email in Sent with that subject and file (null if there is none).
function storedFile(f) {
  const threads = GmailApp.search('in:sent subject:"' + f.subject + '" filename:' + f.name, 0, 5);
  let best = null;
  threads.forEach(t => t.getMessages().forEach(m => {
    if (m.isDraft()) return;
    const a = m.getAttachments().find(x => x.getName() === f.name);
    if (a && (!best || m.getDate() > best.date)) best = { date: m.getDate(), blob: a.copyBlob().setName(f.name) };
  }));
  if (!best) console.error('No "' + f.subject + '" email with ' + f.name + ' in Sent.');
  return best ? best.blob : null;
}

function labelId() {
  const props = PropertiesService.getScriptProperties();
  const cached = props.getProperty('RELAY_LABEL_ID');
  if (cached) return cached;
  const found = (Gmail.Users.Labels.list('me').labels || []).find(l => l.name === RELAY_LABEL);
  const id = found ? found.id : Gmail.Users.Labels.create({
    name: RELAY_LABEL, labelListVisibility: 'labelShow', messageListVisibility: 'show' }, 'me').id;
  props.setProperty('RELAY_LABEL_ID', id);
  return id;
}

// ---- Wake-up -----------------------------------------------------------------------------

function fire(props, n) {
  const url = (props.getProperty('ROUTINE_URL') || '').trim().replace(/\/+$/, '')
    .replace(/(\/routines\/[^/]+)$/, '$1/fire');
  const token = (props.getProperty('ROUTINE_TOKEN') || '').trim();
  if (!url || !token) throw new Error('Set ROUTINE_URL and ROUTINE_TOKEN in Script properties.');
  const res = UrlFetchApp.fetch(url, {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    headers: { Authorization: 'Bearer ' + token, 'anthropic-version': '2023-06-01',
               'anthropic-beta': 'experimental-cc-routine-2026-04-01' },
    payload: JSON.stringify({ text: 'Wake-up from the Gmail watcher: ' + n +
      ' new reply(ies) to a picks email. Run step 9 (approvals) now; check the Sent folder yourself.' })
  });
  if (res.getResponseCode() >= 300) throw new Error('Fire failed: ' + res.getResponseCode() + ' ' + res.getContentText().slice(0, 200));
}
