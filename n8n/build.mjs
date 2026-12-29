// Builds the n8n intake: Drive folder, Gmail label, health watch and error alerts.
//   node n8n/build.mjs [--env .env] [--out build]     for a client: workflows with their addresses, plus credentials.json (secrets, git ignored)
//   node n8n/build.mjs --sample                       writes n8n/workflows with dummy values, to read or import by hand
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
export const IDS = { errors: 'invoicesErrors01', drive: 'invoicesDrive001', gmail: 'invoicesGmail001', health: 'invoicesHealth01' };
const CRED = {
  google: { id: 'invCredGoogle001', name: 'Invoices: Google sign-in', type: 'oAuth2Api' },
  service: { id: 'invCredService01', name: 'Invoices: intake key', type: 'httpHeaderAuth' },
  slack: { id: 'invCredSlack0001', name: 'Invoices: Slack bot token', type: 'httpHeaderAuth' },
};

class Flow {
  constructor(key, name, errors = true) {
    this.doc = { id: IDS[key], name, active: false, nodes: [], connections: {}, pinData: {}, settings: { executionOrder: 'v1', timezone: 'Europe/Paris', ...(errors ? { errorWorkflow: IDS.errors } : {}) } };
  }
  node(name, type, typeVersion, parameters, extra = {}) {
    const n = this.doc.nodes.length;
    this.doc.nodes.push({ id: `${this.doc.id}-${n + 1}`, name, type: `n8n-nodes-base.${type}`, typeVersion, position: [220 * n, 0], parameters, ...extra });
    return this;
  }
  every(expression) { return this.node('Schedule', 'scheduleTrigger', 1.2, { rule: { interval: [{ field: 'cronExpression', expression }] } }); }
  code(name, js) { return this.node(name, 'code', 2, { jsCode: js.trim() }); }
  http(name, credential, parameters, extra = {}) {
    const c = CRED[credential];
    return this.node(name, 'httpRequest', 4.2, { ...(c ? { authentication: 'genericCredentialType', genericAuthType: c.type } : {}), options: { timeout: 60000 }, ...parameters },
      { ...(c ? { credentials: { [c.type]: { id: c.id, name: c.name } } } : {}), retryOnFail: true, maxTries: 3, waitBetweenTries: 2000, ...extra });
  }
  link(...names) { for (let i = 0; i < names.length - 1; i++) this.wire(names[i], 0, names[i + 1]); return this; }
  wire(from, output, to) {
    const main = (this.doc.connections[from] ||= { main: [] }).main;
    while (main.length <= output) main.push([]);
    main[output].push({ node: to, type: 'main', index: 0 });
    return this;
  }
}
const query = (o) => ({ sendQuery: true, queryParameters: { parameters: Object.entries(o).map(([name, value]) => ({ name, value })) } });
const json = (expression) => ({ sendBody: true, specifyBody: 'json', jsonBody: `={{ JSON.stringify(${expression}) }}` });
// One bad file must not hold back the others, so its item leaves by the second output.
const carryOn = { onError: 'continueErrorOutput' };

/** The step both intakes share: hand the file to the service, which stores it before anything else happens. */
function handOver(f, c) {
  return f.http('Hand to the service', 'service', {
    method: 'POST', url: `${c.service}/intake`, sendBody: true, contentType: 'multipart-form-data',
    bodyParameters: { parameters: [
      { parameterType: 'formBinaryData', name: 'file', inputDataFieldName: 'data' },
      ...['source', 'source_id', 'filename', 'link'].map((name) => ({ parameterType: 'formData', name, value: `={{ $json.${name} }}` })),
    ] },
  }, carryOn);
}
/** Runs last. Whatever failed stays in the inbox folder or label and is tried again at the next run. */
function reportFailures(f, ...from) {
  f.code('Report failures', `
const first = $input.first().json;
const reason = typeof first.error === 'string' ? first.error : (first.error && first.error.message) || 'unknown reason';
throw new Error($input.all().length + ' document(s) could not be taken in and will be tried again. First reason: ' + reason);`);
  f.doc.nodes.at(-1).position = [220 * 4, 400];
  for (const [name, output] of from) f.wire(name, output, 'Report failures');
  return f;
}

export function buildWorkflows(c) {
  const flows = [];

  const errors = new Flow('errors', 'Invoices: Error alerts', false).node('On error', 'errorTrigger', 1, {})
    .code('Once per half hour', `
const e = $input.first().json, run = e.execution || {};
const reason = String((run.error && run.error.message) || (e.trigger && e.trigger.error && e.trigger.error.message) || 'unknown error').slice(0, 400);
const seen = $getWorkflowStaticData('global'), key = e.workflow.id, now = Date.now();
if (seen[key] && now - seen[key] < 30 * 60 * 1000) return [];
seen[key] = now;
const clean = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
return [{ json: { text: ':warning: *' + clean(e.workflow.name) + '* stopped at "' + clean(run.lastNodeExecuted || 'start') + '": ' + clean(reason) } }];`)
    .http('Post to Slack', 'slack', { method: 'POST', url: `${c.slack}/api/chat.postMessage`, ...json(`{ channel: ${JSON.stringify(c.channel)}, text: $json.text }`) })
    .code('Check Slack', `if (!$input.first().json.ok) throw new Error('Slack refused the alert: ' + $input.first().json.error);\nreturn [];`)
    .link('On error', 'Once per half hour', 'Post to Slack', 'Check Slack');
  flows.push(errors.doc);

  if (c.drive_folder) {
    const f = new Flow('drive', 'Invoices: From the Drive folder').every(c.poll)
      .http('List new files', 'google', { url: `${c.drive}/files`, ...query({
        q: `'${c.drive_folder}' in parents and trashed = false and mimeType != 'application/vnd.google-apps.folder'`, orderBy: 'createdTime', pageSize: '25',
        fields: 'files(id,name,mimeType,webViewLink)', supportsAllDrives: 'true', includeItemsFromAllDrives: 'true' }) })
      .code('One item per file', `return $input.first().json.files.map((file) => ({ json: file }));`)
      .http('Download', 'google', {
        // Google's own formats have no file to download, so they are exported as PDF.
        url: `=${c.drive}/files/{{ $json.id }}{{ $json.mimeType.startsWith('application/vnd.google-apps.') ? '/export?mimeType=application/pdf' : '?alt=media&supportsAllDrives=true' }}`,
        options: { timeout: 60000, response: { response: { responseFormat: 'file', outputPropertyName: 'data' } } } }, carryOn)
      .code('Describe', `
return $input.all().map((item, i) => {
  const file = $('One item per file').itemMatching(i).json;
  return { json: { source: 'drive', source_id: file.id, filename: file.name, link: file.webViewLink || '' }, binary: item.binary, pairedItem: i };
});`);
    handOver(f, c).http('Move to done', 'google', {
      method: 'PATCH', url: `=${c.drive}/files/{{ $('Describe').item.json.source_id }}`, ...query({ addParents: c.drive_done, removeParents: c.drive_folder, supportsAllDrives: 'true', fields: 'id' }), ...json('{}') }, carryOn);
    f.link('Schedule', 'List new files', 'One item per file', 'Download', 'Describe', 'Hand to the service', 'Move to done');
    flows.push(reportFailures(f, ['Download', 1], ['Hand to the service', 1], ['Move to done', 1]).doc);
  }

  if (c.gmail_label) {
    const f = new Flow('gmail', 'Invoices: From the Gmail label').every(c.poll)
      .http('Read labels', 'google', { url: `${c.gmail}/users/me/labels` })
      .code('Find our labels', `
const id = (name) => { const l = $input.first().json.labels.find((x) => x.name === name); if (!l) throw new Error('Gmail has no label called "' + name + '"'); return l.id; };
return [{ json: { from: id(${JSON.stringify(c.gmail_label)}), to: id(${JSON.stringify(c.gmail_done)}) } }];`)
      .http('List new emails', 'google', { url: `${c.gmail}/users/me/messages`, ...query({ labelIds: '={{ $json.from }}', maxResults: '20' }) })
      .code('One item per email', `return ($input.first().json.messages || []).map((m) => ({ json: { id: m.id } }));`)
      .http('Read the email', 'google', { url: `=${c.gmail}/users/me/messages/{{ $json.id }}`, ...query({ format: 'full' }) }, carryOn)
      .code('Find attachments', `
const out = [];
for (const [i, item] of $input.all().entries()) {
  const m = item.json, found = [];
  const header = (part, name) => ((part.headers || []).find((h) => h.name.toLowerCase() === name) || {}).value || '';
  const walk = (part) => {
    if (part.filename && part.body && part.body.attachmentId) {
      const logo = part.mimeType.startsWith('image/') && header(part, 'content-disposition').startsWith('inline');
      if (!logo && !/\\.(ics|p7s|vcf)$/i.test(part.filename)) found.push(part);
    }
    (part.parts || []).forEach(walk);
  };
  walk(m.payload);
  const base = { source: 'gmail', message: m.id, link: 'https://mail.google.com/mail/#all/' + m.id, expected: Math.max(1, found.length) };
  for (const p of found) out.push({ json: { ...base, source_id: m.id + ':' + p.partId, filename: p.filename, url: ${JSON.stringify(c.gmail)} + '/users/me/messages/' + m.id + '/attachments/' + p.body.attachmentId, mime: p.mimeType }, pairedItem: i });
  // Nothing attached: a person has to see that too.
  if (!found.length) out.push({ json: { ...base, source_id: m.id + ':none', filename: 'Email without a document: ' + header(m.payload, 'subject'), url: '' }, pairedItem: i });
}
return out;`)
      .node('Has a file', 'if', 2.2, { conditions: { options: { caseSensitive: true, leftValue: '', typeValidation: 'loose', version: 2 }, combinator: 'and', conditions: [{ id: 'file', leftValue: '={{ $json.url !== "" }}', rightValue: '', operator: { type: 'boolean', operation: 'true', singleValue: true } }] }, options: {} })
      .http('Download attachment', 'google', { url: '={{ $json.url }}' }, carryOn)
      .code('Describe', `
return $input.all().map((item, i) => {
  const about = $('Find attachments').itemMatching(i).json;
  const data = String(item.json.data || '').replace(/-/g, '+').replace(/_/g, '/') || Buffer.from('This email had no document attached.').toString('base64');
  return { json: about, binary: { data: { data, mimeType: about.mime || 'text/plain', fileName: about.filename } }, pairedItem: i };
});`);
    handOver(f, c).code('Emails that are complete', `
const got = {};
$input.all().forEach((item, i) => { const about = $('Describe').itemMatching(i).json; (got[about.message] ||= { expected: about.expected, count: 0 }).count++; });
return Object.entries(got).filter(([, x]) => x.count >= x.expected).map(([id]) => ({ json: { id } }));`)
      .http('Mark as done', 'google', { method: 'POST', url: `=${c.gmail}/users/me/messages/{{ $json.id }}/modify`, ...json(`{ addLabelIds: [$('Find our labels').first().json.to], removeLabelIds: [$('Find our labels').first().json.from] }`) }, carryOn);
    f.link('Schedule', 'Read labels', 'Find our labels', 'List new emails', 'One item per email', 'Read the email', 'Find attachments', 'Has a file', 'Download attachment', 'Describe', 'Hand to the service', 'Emails that are complete', 'Mark as done').wire('Has a file', 1, 'Describe');
    flows.push(reportFailures(f, ['Read the email', 1], ['Download attachment', 1], ['Hand to the service', 1], ['Mark as done', 1]).doc);
  }

  const health = new Flow('health', 'Invoices: Health check').every('*/5 * * * *')
    .http('Ask the service', '', { url: `${c.service}/health`, options: { timeout: 15000, response: { response: { neverError: true } } } })
    .code('Speak up if it is failing', `
const h = $input.first().json;
if (h.status !== 'ok') throw new Error('The invoice service reports a problem: ' + JSON.stringify(h).slice(0, 300));
return [];`).link('Schedule', 'Ask the service', 'Speak up if it is failing');
  flows.push(health.doc);
  return flows;
}

export function readEnv(file) {
  if (!fs.existsSync(file)) return {};
  return Object.fromEntries(fs.readFileSync(file, 'utf8').split('\n').map((l) => /^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/.exec(l)).filter(Boolean).map(([, k, v]) => [k, v.replace(/^(['"])(.*)\1$/, '$2')]).filter(([, v]) => v !== ''));
}

export const settings = (env) => ({
  poll: env.POLL_CRON || '* * * * *', service: env.SERVICE_URL || 'http://app:8000', drive: env.GOOGLE_DRIVE_URL || 'https://www.googleapis.com/drive/v3', gmail: env.GMAIL_URL || 'https://gmail.googleapis.com/gmail/v1',
  slack: env.SLACK_URL || 'https://slack.com', channel: env.SLACK_CHANNEL || '#invoices', drive_folder: env.DRIVE_INTAKE_FOLDER, drive_done: env.DRIVE_DONE_FOLDER, gmail_label: env.GMAIL_INTAKE_LABEL, gmail_done: env.GMAIL_DONE_LABEL,
});

export function missing(env) {
  const need = ['INTAKE_KEY', 'SLACK_BOT_TOKEN', 'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET'];
  if (env.DRIVE_INTAKE_FOLDER) need.push('DRIVE_DONE_FOLDER');
  if (env.GMAIL_INTAKE_LABEL) need.push('GMAIL_DONE_LABEL');
  if (!env.DRIVE_INTAKE_FOLDER && !env.GMAIL_INTAKE_LABEL) need.push('DRIVE_INTAKE_FOLDER or GMAIL_INTAKE_LABEL');
  return need.filter((k) => !env[k]);
}

export function credentials(env) {
  const make = (key, data) => ({ id: CRED[key].id, name: CRED[key].name, type: CRED[key].type, data });
  return [
    make('google', {
      grantType: 'authorizationCode', clientId: env.GOOGLE_OAUTH_CLIENT_ID, clientSecret: env.GOOGLE_OAUTH_CLIENT_SECRET,
      authUrl: 'https://accounts.google.com/o/oauth2/v2/auth', accessTokenUrl: env.GOOGLE_TOKEN_URL || 'https://oauth2.googleapis.com/token',
      scope: 'https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/gmail.modify', authQueryParameters: 'access_type=offline&prompt=consent', authentication: 'body',
      ...(env.GOOGLE_TOKEN_DATA ? { oauthTokenData: JSON.parse(env.GOOGLE_TOKEN_DATA) } : {}),
    }),
    make('service', { name: 'X-Intake-Key', value: env.INTAKE_KEY }),
    make('slack', { name: 'Authorization', value: 'Bearer ' + env.SLACK_BOT_TOKEN }),
  ];
}

export function write(folder, flows) {
  fs.rmSync(folder, { recursive: true, force: true });
  fs.mkdirSync(folder, { recursive: true });
  for (const f of flows) fs.writeFileSync(path.join(folder, f.name.replace(/^Invoices: /, '').toLowerCase().replace(/\W+/g, '-') + '.json'), JSON.stringify(f, null, 2) + '\n');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const arg = (name, fallback) => { const i = process.argv.indexOf('--' + name); return path.resolve(i > 0 ? process.argv[i + 1] : fallback); };
  if (process.argv.includes('--sample')) {
    write(path.join(root, 'n8n/workflows'), buildWorkflows(settings({ DRIVE_INTAKE_FOLDER: 'YOUR_INTAKE_FOLDER_ID', DRIVE_DONE_FOLDER: 'YOUR_DONE_FOLDER_ID', GMAIL_INTAKE_LABEL: 'Invoices', GMAIL_DONE_LABEL: 'Invoices/Done' })));
  } else {
    const env = readEnv(arg('env', path.join(root, '.env'))), out = arg('out', path.join(root, 'build')), not = missing(env);
    if (not.length) { console.error('Not set yet: ' + not.join(', ')); process.exit(1); }
    const flows = buildWorkflows(settings(env));
    write(path.join(out, 'workflows'), flows);
    fs.writeFileSync(path.join(out, 'workflow-ids.txt'), flows.map((f) => f.id).join('\n') + '\n');
    fs.writeFileSync(path.join(out, 'credentials.json'), JSON.stringify(credentials(env)), { mode: 0o600 });
    console.log(`${flows.length} workflows written`);
  }
}
