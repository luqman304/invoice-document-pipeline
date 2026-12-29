// Runs the real n8n workflows and the real service against a stand-in for Google and Slack.
//   N8N_BIN=/path/to/n8n PYTHON=/path/to/python node --test n8n/intake.test.mjs
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildWorkflows, credentials, settings, write } from './build.mjs';

const root = fileURLToPath(new URL('..', import.meta.url));
const PORT = Number(process.env.TEST_PORT || 5790), APP = PORT + 1, BOX = PORT + 2;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const file = (name) => fs.readFileSync(path.join(root, 'tests/set', name));
const pdf = { mimeType: 'application/pdf' };

const drive = {
  good: { name: '01-moreau-fm-2026-1101.pdf', ...pdf, folder: 'in', data: file('01-moreau-fm-2026-1101.pdf') },
  broken: { name: 'blocked.pdf', ...pdf, folder: 'in', data: null }, // Google refuses this one
  doc: { name: 'Facture Google Doc', mimeType: 'application/vnd.google-apps.document', folder: 'in', data: file('05-northwind-nw-88790.pdf') },
};
const part = (partId, filename, name, mimeType = 'application/pdf', disposition = 'attachment') => ({ partId, filename, mimeType, headers: [{ name: 'Content-Disposition', value: disposition }], body: { attachmentId: name, size: 1 } });
const mail = {
  two: { labels: ['L1'], subject: 'Vos factures', parts: [{ partId: '0', filename: '', mimeType: 'text/plain', body: { size: 3 } }, { partId: '1', filename: '', mimeType: 'multipart/mixed', body: {}, parts: [part('1.1', '03.pdf', '03-moreau-fm-2026-1203.pdf'), part('1.2', '12.jpg', '12-brightside-phone-photo.jpg', 'image/jpeg')] }, part('2', 'logo.png', 'none', 'image/png', 'inline; filename=logo.png')] },
  none: { labels: ['L1'], subject: 'Where is my payment?', parts: [] },
};
const slack = [];
const google = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const url = new URL(req.url, 'http://x'), body = chunks.length ? Buffer.concat(chunks).toString() : '';
  const send = (status, data, type = 'application/json') => { res.writeHead(status, { 'content-type': type }); res.end(Buffer.isBuffer(data) ? data : JSON.stringify(data)); };
  if (url.pathname === '/slack/api/chat.postMessage') { slack.push(JSON.parse(body).text); return send(200, { ok: req.headers.authorization === 'Bearer sandbox-slack' }); }
  if (req.headers.authorization !== 'Bearer sandbox-google') return send(401, { error: { message: 'bad token' } });
  const [, api, ...rest] = url.pathname.split('/');
  if (api === 'drive') {
    const id = rest[1], f = drive[id];
    if (!id) return send(200, { files: Object.entries(drive).filter(([, x]) => url.searchParams.get('q').startsWith(`'${x.folder}'`)).map(([key, x]) => ({ id: key, name: x.name, mimeType: x.mimeType, webViewLink: 'https://drive.example/' + key })) });
    if (req.method === 'PATCH') {
      // Two runs can overlap and move the same file twice, which changes nothing. Any other folders are refused, and the test then fails.
      const p = url.searchParams, right = p.get('removeParents') === 'in' && p.get('addParents') === 'done';
      if (right) f.folder = 'done';
      return right ? send(200, { id }) : send(400, { error: { message: 'wrong folders' } });
    }
    if (!f.data || (f.mimeType.includes('google-apps') !== (rest[2] === 'export'))) return send(403, { error: { message: 'This file cannot be downloaded' } });
    return send(200, f.data, 'application/pdf');
  }
  const [, , , kind, id, action, attachment] = rest;
  if (kind === 'labels') return send(200, { labels: [{ id: 'L1', name: 'Invoices' }, { id: 'L2', name: 'Invoices/Done' }] });
  if (!id) return send(200, { messages: Object.keys(mail).filter((k) => mail[k].labels.includes(url.searchParams.get('labelIds'))).map((k) => ({ id: k })), resultSizeEstimate: 0 });
  if (action === 'attachments') return send(200, { size: 1, data: file(attachment).toString('base64url') });
  if (action === 'modify') { const b = JSON.parse(body); mail[id].labels = mail[id].labels.filter((l) => !b.removeLabelIds.includes(l)).concat(b.addLabelIds); return send(200, { id }); }
  return send(200, { id, labelIds: mail[id].labels, payload: { partId: '', filename: '', mimeType: 'multipart/mixed', headers: [{ name: 'Subject', value: mail[id].subject }], body: {}, parts: mail[id].parts } });
});

const work = fs.mkdtempSync(path.join(process.env.INVOICES_TMP || os.tmpdir(), 'invoices-n8n-')), children = [];
const start = (cmd, args, env, log) => { const c = spawn(cmd, args, { cwd: root, env: { ...process.env, ...env }, stdio: ['ignore', fs.openSync(path.join(work, log), 'w'), fs.openSync(path.join(work, log), 'a')] }); children.push(c); return c; };
const startApp = () => start(process.env.PYTHON || 'python3', ['-m', 'sandbox.run'], { PORT: String(APP), EMPTY: '1', PYTHONPATH: path.join(root, 'src') }, 'app.log');
const page = async (p) => (await fetch(`http://127.0.0.1:${APP}${p}`, { headers: { authorization: 'Basic ' + Buffer.from('t:sandbox-admin').toString('base64') } })).text();
async function until(check, what, seconds = 45) {
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await sleep(500)) { try { const v = await check(); if (v) return v; } catch { /* not up yet */ } }
  throw new Error(`Timed out waiting for ${what}, see ${work}. Slack: ${JSON.stringify(slack)}`);
}

before(async () => {
  await new Promise((r) => google.listen(BOX, '127.0.0.1', r));
  startApp();
  const box = `http://127.0.0.1:${BOX}`;
  const env = {
    POLL_CRON: '*/4 * * * * *', SERVICE_URL: `http://127.0.0.1:${APP}`, GOOGLE_DRIVE_URL: `${box}/drive/files`.replace('/files', ''), GMAIL_URL: `${box}/gmail/v1`, SLACK_URL: `${box}/slack`, INTAKE_KEY: 'sandbox-intake', SLACK_BOT_TOKEN: 'sandbox-slack',
    GOOGLE_OAUTH_CLIENT_ID: 'x', GOOGLE_OAUTH_CLIENT_SECRET: 'y', GOOGLE_TOKEN_DATA: JSON.stringify({ access_token: 'sandbox-google', token_type: 'Bearer', refresh_token: 'r', expires_in: 3600 }),
    DRIVE_INTAKE_FOLDER: 'in', DRIVE_DONE_FOLDER: 'done', GMAIL_INTAKE_LABEL: 'Invoices', GMAIL_DONE_LABEL: 'Invoices/Done',
  };
  const flows = buildWorkflows(settings(env));
  write(path.join(work, 'workflows'), flows);
  fs.writeFileSync(path.join(work, 'credentials.json'), JSON.stringify(credentials(env)));
  const n8n = {
    N8N_USER_FOLDER: work, N8N_PORT: String(PORT), N8N_LISTEN_ADDRESS: '127.0.0.1', N8N_RUNNERS_BROKER_PORT: String(PORT + 3), N8N_ENCRYPTION_KEY: 'test-only-key', N8N_DIAGNOSTICS_ENABLED: 'false',
    N8N_VERSION_NOTIFICATIONS_ENABLED: 'false', N8N_TEMPLATES_ENABLED: 'false', N8N_LOG_LEVEL: 'warn',
  };
  const cli = (...args) => execFileSync(process.env.N8N_BIN, args, { env: { ...process.env, ...n8n }, stdio: 'pipe' });
  cli('import:credentials', '--input=' + path.join(work, 'credentials.json'));
  cli('import:workflow', '--separate', '--input=' + path.join(work, 'workflows'));
  for (const f of flows) cli('publish:workflow', '--id=' + f.id);
  start(process.env.N8N_BIN, ['start'], n8n, 'n8n.log');
});
after(() => { children.forEach((c) => c.kill('SIGTERM')); google.close(); google.closeAllConnections(); });

test('files from Drive and Gmail arrive once, are moved, and one blocked file does not stop the others', async () => {
  await until(() => drive.good.folder === 'done' && drive.doc.folder === 'done', 'Drive files to move');
  await until(() => mail.two.labels[0] === 'L2' && mail.none.labels[0] === 'L2', 'emails to be marked');
  assert.equal(drive.broken.folder, 'in');
  const list = await until(async () => { const t = await page('/documents'); return !t.includes('Being read') && t; }, 'documents to be read');
  for (const text of ['FM-2026-1101', 'NW-88790', 'FM-2026-1203', 'B-5533', 'Email without a document: Where is my payment?']) assert.equal(list.split(text).length, 2, text);
  assert.ok(!list.includes('logo.png'));
  await until(() => slack.some((t) => t.includes('Drive folder') && t.includes('1 document(s) could not be taken in')), 'the alert');
});

test('service stopped: staff are told once, nothing is lost, and work resumes', async () => {
  const before = slack.length;
  children[0].kill('SIGTERM');
  drive.late = { name: 'late.pdf', ...pdf, folder: 'in', data: file('06-northwind-nw-88791.pdf') };
  await sleep(12_000);
  assert.equal(drive.late.folder, 'in');
  startApp();
  await until(() => drive.late.folder === 'done', 'the late file');
  await until(async () => (await page('/documents')).includes('NW-88791'), 'the late invoice');
  assert.ok(slack.slice(before).filter((t) => t.includes('Drive folder')).length === 0, 'the same workflow alerts at most once per half hour');
});
