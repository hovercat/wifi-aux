// Checks that nobody gets in without the secret. Needs a running server.py --public:
// node tests/public.mjs '<link from the QR code>'
const link = new URL(process.argv[2]);
const secret = link.hash.slice(1);

async function expect(what, status, path, options) {
	const response = await fetch(new URL(path, link.origin), options);
	if (response.status !== status) throw new Error(`${what}: got ${response.status}, not ${status}`);
	console.log('ok:', what);
	return response;
}
const post = (authorization, body = '{}') => ({
	method: 'POST',
	headers: authorization ? { authorization } : {},
	body
});

const page = await expect('page loads', 200, '/');
if ((await page.text()).includes(secret)) throw new Error('the page contains the secret');
if (!page.headers.get('content-security-policy')) throw new Error('no security headers');
for (const path of ['/offer', '/delay']) {
	await expect(`${path} without secret`, 401, path, post());
	await expect(`${path} with wrong secret`, 401, path, post(`Bearer ${secret.slice(1)}x`));
	await expect(`${path} with secret, bad body`, 400, path, post(`Bearer ${secret}`));
	await expect(`${path} with secret in capitals`, 400, path, post(`Bearer ${secret.toUpperCase()}`));
}
await expect('secret in the query does not count', 401, `/offer?${secret}`, post());
await expect('no microphone', 405, '/microphone', post(`Bearer ${secret}`));
await expect('no problem reports', 405, '/problem', post(`Bearer ${secret}`));
await expect('no files outside the page', 404, '/..%2f..%2fserver.py');
await expect('no huge bodies', 413, '/offer', post(`Bearer ${secret}`, 'x'.repeat(100_000)));
