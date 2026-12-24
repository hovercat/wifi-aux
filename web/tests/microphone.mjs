// Lends a fake phone microphone (440 Hz beeps) to the PC and checks what programs there record.
// Needs a running server.py: node tests/microphone.mjs http://<lan-ip>:8765
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from 'playwright';

const url = process.argv[2];
const device = process.env.MIC ?? 'wifi_aux_mic';
const dir = mkdtempSync(join(tmpdir(), 'wifi-aux-'));
const beeps = join(dir, 'beeps.wav');
execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i',
	'aevalsrc=0.3*sin(2*PI*440*t)*lt(mod(t\\,0.5)\\,0.25):s=48000:d=10', beeps]);

function record() {
	return execFileSync('timeout', ['2', 'parec', `--device=${device}`, '--format=s16le', '--rate=48000', '--channels=1', '--latency-msec=20'],
		{ stdio: ['ignore', 'pipe', 'inherit'], maxBuffer: 1e7 });
}
/** Loudness and pitch of two seconds from the virtual microphone. */
function recorded() {
	let raw;
	try { raw = record(); } catch (e) { raw = e.stdout; } // timeout ends it with an error code
	const all = new Int16Array(raw.buffer.slice(raw.byteOffset, raw.byteOffset + (raw.length & ~1)));
	const samples = all.subarray(4800); // PipeWire may start with a few ms left over from the last recording
	let peak = 0, rises = 0, loud = 0;
	for (const s of samples) peak = Math.max(peak, Math.abs(s));
	for (let i = 1; i < samples.length; i++) {
		if (Math.abs(samples[i]) > peak / 20) loud = i;
		if (i - loud < 100 && samples[i - 1] < 0 && samples[i] >= 0) rises++;
	}
	return { peak, beepHz: Math.round(rises / (samples.length / 48000) * 2) };
}

const browser = await chromium.launch({
	executablePath: process.env.CHROMIUM,
	args: ['--no-sandbox', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', `--use-file-for-fake-audio-capture=${beeps}`]
});
try {
	const page = await browser.newPage({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 } });
	page.on('pageerror', (e) => console.log('page error:', e.message));
	let asked = 0;
	await page.exposeFunction('countAsk', () => asked++);
	await page.addInitScript(() => {
		const devices = navigator.mediaDevices;
		if (!devices) return;
		const ask = devices.getUserMedia.bind(devices);
		devices.getUserMedia = (c) => (window.countAsk(), ask(c));
	});
	await page.goto(url.replace('http:', 'https:').replace(/:(\d+)/, (_, p) => `:${Number(p) + 1}`));
	await page.waitForTimeout(1500);
	if (asked) throw new Error('asked for the microphone without being told to');

	await page.goto(url);
	await page.evaluate(() => localStorage.setItem('buffer', '120'));
	await page.reload();
	await page.getByRole('button', { name: 'Use phone as microphone' }).click();
	await page.waitForURL(/^https:/);
	await page.getByText('The PC hears you').waitFor({ timeout: 15000 });
	await page.waitForTimeout(1500);
	const on = recorded();
	console.log('microphone on:', on, 'sound:', await page.locator('p.text-xl').innerText(), 'asked:', asked);
	if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT, fullPage: true });
	await page.getByText('120 ms').waitFor({ timeout: 1000 }); // settings came along
	if (on.peak < 1000) throw new Error('the PC hears nothing');

	await page.getByRole('button', { name: 'Turn microphone off' }).click();
	await page.waitForTimeout(1500);
	const off = recorded();
	console.log('microphone off:', off);
	if (off.peak > 50) throw new Error('still sending after switching off');
	console.log('ok');
} finally {
	await browser.close();
	rmSync(dir, { recursive: true });
}
