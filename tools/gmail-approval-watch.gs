/**
 * Jarvis: wake the Internship scan as soon as you reply to a picks email.
 *
 * Runs in your own Google account (script.google.com). Every minute it looks in your
 * Sent folder for replies to "Jarvis: N internship picks for DAY" emails and, for each
 * new one, fires the Internship scan's API trigger. It sends only a wake-up note; Jarvis
 * itself re-reads your Sent folder and decides what you approved, so nothing in this
 * script can approve an application on its own.
 *
 * Setup (once):
 *   1. script.google.com -> New project, paste this file, save.
 *   2. Project Settings -> Script properties -> add:
 *        ROUTINE_URL   = the Internship scan's API trigger URL (ends in /routines/trig_...)
 *        ROUTINE_TOKEN = that trigger's token
 *   3. Run setup() once and allow the Gmail permission it asks for.
 * To stop: run teardown(), or delete the project.
 */

const QUERY = 'in:sent subject:"internship picks for" newer_than:2d';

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
  const seen = JSON.parse(props.getProperty('SEEN') || '[]');
  const me = Session.getActiveUser().getEmail().toLowerCase();
  const fresh = [];
  GmailApp.search(QUERY, 0, 20).forEach(thread => {
    thread.getMessages().forEach(m => {
      const id = m.getId();
      if (seen.includes(id)) return;
      if (!m.getFrom().toLowerCase().includes(me)) return;   // only messages you sent
      if (!/^re:/i.test(m.getSubject())) return;              // only replies, not the digest itself
      fresh.push(id);
    });
  });
  if (!fresh.length) return;
  if (silent !== true) fire(props, fresh.length);
  props.setProperty('SEEN', JSON.stringify(seen.concat(fresh).slice(-200)));
}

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
