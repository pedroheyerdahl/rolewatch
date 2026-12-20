// @ts-check
import { randomUUID } from 'node:crypto';
import { json, text } from 'node:stream/consumers';
import { setTimeout as delay } from 'node:timers/promises';

/**
 * The Rolewatch API the pilot browser tests talk to. Each reply names the API's
 * response model, so a changed response shape fails the type check here.
 * @typedef {import('../../lib/api-types').components['schemas']} Api
 * @typedef {import('node:http').IncomingMessage} Request
 * @typedef {import('node:http').ServerResponse} Response
 * @typedef {{ id: string, email: string, email_verified: boolean }} Account
 */

const productFeedback = new Map();
let productFeedbackSeenId = 0;
const newFeedbackCount = () => productFeedback.size - productFeedbackSeenId;
const invitations = new Map();
/** @type {Map<string, Api['InviteRequest']>} */
const requests = new Map();
const guestPreviews = new Map();
const previewResumes = new Map();
const guestClaims = new Map();
const countries = { BR: 'Brazil', US: 'United States' };
/** @type {Api['GuestMatch'][]} */
const guestMatches = [
  {
    title: 'Data Engineer',
    company: 'Acme',
    location: 'Remote',
    salary: 'R$ 18,000 a month',
    work_location: { arrangement: 'remote', places: ['Brazil'] },
    needs_review: false,
    relationship: 'target',
    fit_reason: 'The role builds data pipelines using Python.',
  },
  {
    title: 'Analytics Engineer',
    company: 'Lumen Freight',
    location: 'Remote',
    salary: null,
    work_location: null,
    needs_review: true,
    relationship: 'adjacent',
    fit_reason: 'The role uses SQL but focuses on analytics and reporting.',
  },
];

/**
 * @template {keyof Api} Model
 * @param {Response} response
 * @param {Model} _model
 * @param {Api[Model]} body
 */
function reply(response, _model, body) {
  response.end(JSON.stringify(body));
  return true;
}

/** A reply the API sends without a response model: an error, or an empty acknowledgement.
 * @param {Response} response
 * @param {number} status
 * @param {unknown} [body] */
function bare(response, status, body = {}) {
  response.writeHead(status).end(JSON.stringify(body));
  return true;
}

/** @param {Request} request @returns {Promise<any>} */
const sent = (request) => json(request);

/**
 * Answers a Rolewatch API request, or returns false when the path is not one of its routes.
 * @param {Account} admin
 * @returns {(request: Request, response: Response, url: URL, account: Account | undefined) => Promise<boolean>}
 */
export function rolewatchApi(admin) {
  const workspaceOwners = new Set([admin.id]);
  /** @type {Api['AdminWorkspace']} */
  const workspace = {
    id: 'pilot-workspace',
    auth_subject: admin.id,
    email: admin.email,
    invite_source: null,
    joined_at: null,
    last_activity_at: null,
    blocked_at: null,
    is_self: true,
    last_admin_action: {
      reason: 'https://support.example.test/case/' + 'aB3d5'.repeat(42),
      blocked: false,
      admin_subject: admin.id,
      recorded_at: '2026-12-08T12:00:00Z',
    },
    matches: 0,
    opened_posts: 17,
    applications: 7,
    skipped: 4,
    openai_calls: 127,
    input_tokens: 945038,
    output_tokens: 99630,
    openai_estimated_dollars: 0.704,
    exa_calls: 73,
    exa_estimated_dollars: 1234.56,
  };

  return async (request, response, url, account) => {
    const route = `${request.method} ${url.pathname}`;
    if (route === 'POST /internal/invite-requests') {
      const { email, source } = await sent(request);
      if (!requests.has(email))
        requests.set(email, { email, source, requested_at: new Date().toISOString() });
      return bare(response, 201, { ok: true });
    }
    if (route === 'POST /internal/product-feedback') {
      const { submission_id, message } = await sent(request);
      if (!submission_id) return bare(response, 422);
      if (!productFeedback.has(submission_id)) {
        productFeedback.set(submission_id, {
          id: productFeedback.size + 1,
          message,
          received_at: new Date().toISOString(),
        });
      }
      return bare(response, 201, { ok: true });
    }
    if (route === 'GET /api/countries') {
      return reply(response, 'LocationCatalog', { countries, regions: {}, subregions: {} });
    }
    if (route === 'GET /internal/guest-preview') {
      return reply(response, 'GuestPreviewOptions', { countries, title_limit: 5, focus_limit: 8 });
    }
    if (route === 'GET /internal/guest-preview/status') {
      const previewId = url.searchParams.get('preview_id');
      return reply(response, 'GuestPreviewStatus', {
        revision: guestPreviews.get(previewId)?.revision ?? null,
      });
    }
    if (route === 'POST /internal/guest-preview/resume') {
      await text(request);
      const preview_id = String(request.headers['x-preview-id'] || randomUUID());
      const resume_revision = randomUUID();
      guestPreviews.delete(preview_id);
      previewResumes.set(preview_id, resume_revision);
      return reply(response, 'GuestResume', {
        preview_id,
        resume_revision,
        titles: ['Data Engineer', 'Analytics Engineer', 'Data Analyst', 'Data Lead'],
        skills: ['Python', 'SQL'],
      });
    }
    if (route === 'POST /internal/guest-preview') {
      const {
        preview_id = randomUUID(),
        answers,
        revision = randomUUID(),
        resume_revision,
      } = await sent(request);
      const stream = request.headers.accept === 'application/x-ndjson';
      if (answers.titles.includes('Expired preview fixture')) return bare(response, 410);
      if (resume_revision && previewResumes.get(preview_id) !== resume_revision)
        return bare(response, 412);
      guestPreviews.set(preview_id, { answers, revision });
      if (answers.titles.includes('Preview response lost')) {
        response.destroy();
        return true;
      }
      /** @type {Api['GuestPreviewResult']} */
      const result = { preview_id, matches: guestMatches, revision };
      if (stream) {
        response.writeHead(200, { 'content-type': 'application/x-ndjson' });
        response.write('{"type":"checking","checked":2}\n');
        await delay(750);
        response.end(JSON.stringify({ type: 'result', status: 200, ...result }) + '\n');
        return true;
      }
      return reply(response, 'GuestPreviewResult', result);
    }
    if (!account) return false;
    const existingOnly = route === 'GET /api/session/existing';
    if (route === 'GET /api/session' || existingOnly) {
      if (existingOnly && !workspaceOwners.has(account.id)) return bare(response, 412);
      const inviteOnly = process.env.ROLEWATCH_INVITE_ONLY === 'true';
      if (!account.email_verified || (inviteOnly && account.email === 'uninvited@example.test')) {
        return bare(response, 403);
      }
      const open_signup_completed = !inviteOnly && !workspaceOwners.has(account.id);
      workspaceOwners.add(account.id);
      return reply(response, 'SessionAdmission', { ok: true, open_signup_completed });
    }
    if (route === 'POST /api/guest-preview/claim-selected') {
      const { preview_id, revision } = await sent(request);
      const saved = guestPreviews.get(preview_id);
      const answers = revision && saved?.revision === revision ? saved.answers : null;
      guestClaims.set(account.id, answers);
      return reply(response, 'GuestPreviewClaim', {
        claimed: Boolean(answers),
        status: answers ? 'claimed' : 'stale',
      });
    }
    // Fixture only: what signup carried into the account.
    if (route === 'GET /api/guest-preview/claim') {
      return bare(response, 200, guestClaims.get(account.id) ?? null);
    }
    if (account.id !== admin.id) return false;
    if (route === 'GET /api/admin/product-feedback') {
      const before = Number(url.searchParams.get('before') ?? Infinity);
      const entries = [...productFeedback.values()]
        .filter(({ id }) => id < before)
        .slice(-26)
        .reverse();
      return reply(response, 'ProductFeedbackPage', {
        entries: entries.slice(0, 25),
        next_before: entries.length > 25 ? entries[24].id : null,
        new_count: newFeedbackCount(),
      });
    }
    if (route === 'PUT /api/admin/product-feedback/seen') {
      const { through_id } = await sent(request);
      if (!Number.isInteger(through_id) || through_id < 1 || through_id > productFeedback.size) {
        return bare(response, 404);
      }
      productFeedbackSeenId = Math.max(productFeedbackSeenId, through_id);
      return reply(response, 'ProductFeedbackCount', { new_count: newFeedbackCount() });
    }
    if (route === 'GET /api/session/access') {
      return reply(response, 'SessionAccess', { is_admin: true });
    }
    // Fixture only: echoes the upload so tests can see what the web proxy let through.
    if (route === 'POST /api/profile/resume/preview') {
      const preview = await text(request);
      await delay(500);
      return bare(response, 200, { preview });
    }
    if (route === 'GET /api/admin/workspaces') {
      return reply(response, 'AdminOverview', {
        workspaces: [workspace],
        invite_only: process.env.ROLEWATCH_INVITE_ONLY === 'true',
        occupied_seats: 1,
        workspace_limit: null,
        invitations: [...invitations].map(([email, state]) => ({
          email,
          ...state,
          source: requests.get(email)?.source ?? null,
        })),
        invite_requests: [...requests.values()].filter(({ email }) => !invitations.has(email)),
        spend: { today: 0, ceiling: 20, background: 0, background_ceiling: 15 },
      });
    }
    if (route === 'POST /api/admin/invitations/approve') {
      const { email, send_email } = await sent(request);
      const saved = invitations.get(email) ?? {
        approved_at: new Date().toISOString(),
        email_sent_at: null,
      };
      if (send_email && !email.startsWith('retry-'))
        saved.email_sent_at ??= new Date().toISOString();
      invitations.set(email, saved);
      return reply(response, 'Invitation', {
        email,
        status: 'ready',
        email_sent: send_email ? Boolean(saved.email_sent_at) : null,
        workspace_id: null,
      });
    }
    if (route === 'POST /api/admin/invitations/email') {
      const { email, approved_at, resend_if_sent_at } = await sent(request);
      const saved = invitations.get(email);
      if (saved?.approved_at !== approved_at) return bare(response, 404);
      if (saved.email_sent_at === (resend_if_sent_at ?? null)) {
        saved.email_sent_at = new Date().toISOString();
      }
      return reply(response, 'Invitation', {
        email,
        status: 'ready',
        email_sent: true,
        workspace_id: null,
      });
    }
    if (route === 'POST /api/admin/invitations/cancel') {
      const { email, approved_at } = await sent(request);
      if (invitations.get(email)?.approved_at !== approved_at) return bare(response, 404);
      invitations.delete(email);
      return reply(response, 'InvitationCanceled', { canceled: true });
    }
    if (route === 'POST /api/admin/invite-requests/decline') {
      const { email } = await sent(request);
      requests.delete(email);
      return reply(response, 'InviteRequestDeclined', { declined: true });
    }
    return false;
  };
}
