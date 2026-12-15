"""Zelftest voor DASHBOARD_API_TOKEN (vanuit app/): python test_api_token.py"""
import os
import tempfile

tmp = tempfile.mkdtemp()
os.environ.update(FLASK_SECRET_KEY='s'*32, OAUTH_CLIENT_ID='x', OAUTH_CLIENT_SECRET='x', ALLOWED_USERS='jason',
                  DASHBOARD_API_TOKEN='d'*32, DISABLE_SCHEDULER='true', DATA_DIR=tmp, HOST_ROOT=tmp)
import app as dash  # noqa: E402
c = dash.app.test_client()
ok = {'Authorization': 'Bearer ' + 'd'*32}
assert c.get('/api/audit').status_code == 401                                  # geen token
assert c.get('/api/audit', headers={'Authorization': 'Bearer fout'}).status_code == 401
assert c.get('/api/audit', headers=ok).status_code == 200                       # toegestaan endpoint
assert c.get('/api/audit', headers={**ok, 'X-Forwarded-For': '1.2.3.4'}).status_code == 401  # via proxy
assert c.get('/api/links', headers=ok).status_code == 401                       # buiten allowlist
assert c.post('/api/action/reboot', headers=ok).status_code == 403              # buiten allowlist: CSRF-check blijft
assert c.post('/api/firewall/rule', headers=ok).status_code == 403
r = c.post('/api/service/ssh/bogus', headers=ok)                                # allowlist-endpoint, geen Origin nodig
assert r.status_code == 400, (r.status_code, r.json)
r = c.post('/api/service/niet-in-allowlist/restart', headers=ok)
assert r.status_code == 403, r.json
assert c.get('/system', headers=ok).status_code == 302                          # pagina's niet via token
log = c.get('/api/audit', headers=ok).json['data']
assert log[0]['user'] == 'claude', log[0]
print('ok')
