// Innovative Ai CRM — k6 load test: logged-in staff working through a normal day.
//
// Run through loadtests/run_local.sh (sets everything up), or directly:
//   docker run --rm -i grafana/k6 run -e BASE=https://crm.office.lan -e PASSWORD=... -e VUS=100 - < crm.js
//
// Each virtual user (VU) is one staff member with a browser session: it logs in once, then repeats a mix of
// reads (dashboard, follow-ups, customer search by name/phone digits, enquiry lists and details, pipeline
// board, assistant, business dashboard for managers/owner) and writes (note, contact + next follow-up, new
// travel enquiry) with human think time between clicks. Users: load.owner, load.manager01-10,
// load.sales001-100 (from generate_load_data). Only fictional load data is touched.
import http from 'k6/http';
import { check, sleep, group } from 'k6';
import { Counter } from 'k6/metrics';

const BASE = __ENV.BASE || 'https://crm.load.lan';
const PASSWORD = __ENV.PASSWORD;
const VUS = parseInt(__ENV.VUS || '50', 10);
const RAMP = __ENV.RAMP || '1m';
const HOLD = __ENV.HOLD || '3m';
const THINK_MIN = parseFloat(__ENV.THINK_MIN || '3');
const THINK_MAX = parseFloat(__ENV.THINK_MAX || '10');
const MANAGERS = parseInt(__ENV.MANAGERS || '10', 10);
const SALES = parseInt(__ENV.SALES || '100', 10);

const writes = new Counter('crm_writes');
const writeFailures = new Counter('crm_write_failures');

export const options = {
  // The local test server uses Caddy's own CA (tls internal), which this container does not trust.
  insecureSkipTLSVerify: true,
  scenarios: {
    staff: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: RAMP, target: VUS },
        { duration: HOLD, target: VUS },
        { duration: '20s', target: 0 },
      ],
      gracefulRampDown: '20s',
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
    'http_req_duration{kind:read}': ['p(95)<1000'],
    'http_req_duration{kind:write}': ['p(95)<1500'],
    // Login is deliberately slow (PBKDF2 password hashing) and happens once per session.
    'http_req_duration{kind:login}': ['p(95)<3000'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

function pad(n, width) {
  return String(n).padStart(width, '0');
}

function userFor(vu) {
  if (vu % 50 === 0) return { username: 'load.owner', role: 'owner' };
  if (vu % 10 === 0) return { username: `load.manager${pad(((vu / 10) % MANAGERS) + 1, 2)}`, role: 'manager' };
  return { username: `load.sales${pad((vu % SALES) + 1, 3)}`, role: 'sales' };
}

function think() {
  sleep(THINK_MIN + Math.random() * (THINK_MAX - THINK_MIN));
}

function get(path, name) {
  const res = http.get(`${BASE}${path}`, { tags: { name, kind: 'read' } });
  check(res, { [`${name} 200`]: (r) => r.status === 200 });
  return res;
}

function submit(res, selector, fields, name) {
  // Django's CSRF check over HTTPS requires a same-origin Referer, as a browser sends.
  const out = res.submitForm({
    formSelector: selector,
    fields,
    params: { tags: { name, kind: 'write' }, headers: { Referer: res.url } },
  });
  // A successful POST redirects back to the page (followed by k6); a form error re-renders with 200 + errors.
  const ok = check(out, {
    [`${name} saved`]: (r) => r.status === 200 && !r.body.includes('errorlist') && !r.body.includes('msg-error'),
  });
  writes.add(1);
  if (!ok) writeFailures.add(1);
  return out;
}

const state = {};

function login() {
  const user = userFor(__VU);
  const page = get('/accounts/login/', 'login page');
  const res = page.submitForm({
    formSelector: 'form',
    fields: { username: user.username, password: PASSWORD },
    params: { tags: { name: 'login', kind: 'login' }, headers: { Referer: page.url } },
  });
  const ok = check(res, { 'logged in': (r) => r.status === 200 && r.url.indexOf('/accounts/login/') === -1 });
  state.user = ok ? user : null;
}

function firstLink(res, pattern) {
  const m = res.body.match(pattern);
  return m ? m[1] : null;
}

function openEnquiry() {
  const list = get('/enquiries/', 'enquiry list');
  const id = firstLink(list, /href="\/enquiries\/(\d+)\/"/);
  if (!id) return null;
  think();
  return get(`/enquiries/${id}/`, 'enquiry detail');
}

const SEARCH_NAMES = ['Sharma', 'Patil', 'Nair', 'Khan', 'Mehta', 'Iyer', 'Gill', 'Rao'];
const DESTINATIONS = ['Goa', 'Kerala', 'Dubai', 'Manali', 'Bali', 'Kashmir'];

export default function () {
  if (!state.user) {
    login();
    if (!state.user) {
      sleep(5);
      return;
    }
    think();
  }
  const r = Math.random() * 100;
  const isLead = state.user.role !== 'sales';
  group(isLead && r < 10 ? 'business dashboard' : 'staff work', () => {
    if (isLead && r < 10) {
      get('/reports/', 'business dashboard');
    } else if (r < 25) {
      get('/', 'home dashboard');
    } else if (r < 38) {
      get('/followups/?tab=today', 'follow-ups today');
    } else if (r < 44) {
      get('/followups/?tab=overdue', 'follow-ups overdue');
    } else if (r < 54) {
      get(`/customers/?q=${pad(Math.floor(Math.random() * 99999), 5)}`, 'customer search phone');
    } else if (r < 62) {
      get(`/customers/?q=${SEARCH_NAMES[Math.floor(Math.random() * SEARCH_NAMES.length)]}`, 'customer search name');
    } else if (r < 76) {
      openEnquiry();
    } else if (r < 81) {
      get('/enquiries/board/', 'pipeline board');
    } else if (r < 85) {
      get('/assistant/?q=' + (Math.random() < 0.5 ? 'departures' : 'balances'), 'assistant');
    } else if (r < 91) {
      const detail = openEnquiry();
      if (detail && detail.body.includes('name="body"')) {
        think();
        submit(detail, 'form[action$="/note/"]', { body: 'Load test: customer asked for hotel options.' }, 'add note');
      }
    } else if (r < 97) {
      const detail = openEnquiry();
      if (detail && detail.body.includes('/contact/"')) {
        think();
        submit(
          detail,
          'form[action$="/contact/"]',
          { channel: 'call', outcome: 'interested', notes: 'Load test call', next_channel: 'whatsapp' },
          'record contact',
        );
      }
    } else {
      const found = get(`/customers/?q=${SEARCH_NAMES[Math.floor(Math.random() * SEARCH_NAMES.length)]}`, 'customer search name');
      const id = firstLink(found, /href="\/customers\/(\d+)\/"/);
      if (id) {
        think();
        const form = get(`/enquiries/new/?customer=${id}`, 'new enquiry form');
        if (form.body.includes('travel-destination')) {
          think();
          const dest = DESTINATIONS[Math.floor(Math.random() * DESTINATIONS.length)];
          submit(
            form,
            'form:has(input[name="requirement"])',
            {
              source: 'phone',
              requirement: `${dest} trip (load test)`,
              'travel-destination': dest,
              'travel-travellers': '2',
            },
            'create enquiry',
          );
        }
      }
    }
  });
  think();
}
