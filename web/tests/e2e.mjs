// Plays 440 Hz left / 880 Hz right on the PC and checks what the "phone" hears.
// Needs a running server.py: node tests/e2e.mjs http://<lan-ip>:8765
import { spawn } from 'node:child_process';
import { chromium } from 'playwright';

const url = process.argv[2];
const tone =
	process.platform === 'win32'
		? spawn('python', ['-c', `
import subprocess, tempfile, winsound
wav = tempfile.mktemp(suffix='.wav')
subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'aevalsrc=0.3*sin(2*PI*440*t)|0.3*sin(2*PI*880*t):s=48000:d=60', wav], check=True)
winsound.PlaySound(wav, winsound.SND_FILENAME)
`], { stdio: 'inherit' })
		: spawn('sh', ['-c',
			`ffmpeg -v error -f lavfi -i "aevalsrc=0.3*sin(2*PI*440*t)|0.3*sin(2*PI*880*t):s=48000:d=60" -f s16le - | paplay --raw --format=s16le --rate=48000 --channels=2`
		], { detached: true, stdio: 'inherit' });

const browser = await chromium.launch({
	executablePath: process.env.CHROMIUM,
	args: ['--no-sandbox']
});
try {
	const page = await browser.newPage({ ignoreHTTPSErrors: true, viewport: { width: 390, height: 844 } });
	page.on('pageerror', (e) => console.log('page error:', e.message));
	await page.goto(url);
	// Sound starts by itself where the browser allows it.
	await page.waitForTimeout(1500);
	const start = page.getByRole('button', { name: 'Start' });
	if (await start.isVisible()) await start.click();
	await page.getByText('Playing').waitFor({ timeout: 15000 });
	await page.waitForTimeout(3000);
	const heard = await page.evaluate(async () => {
		const ctx = new AudioContext({ sampleRate: 48000 });
		await ctx.resume();
		const source = ctx.createMediaStreamSource(document.querySelector('audio').srcObject);
		const split = ctx.createChannelSplitter(2);
		source.connect(split);
		const analysers = [0, 1].map((i) => {
			const a = new AnalyserNode(ctx, { fftSize: 8192 });
			split.connect(a, i);
			return a;
		});
		await new Promise((r) => setTimeout(r, 1500));
		return {
			secure: isSecureContext,
			peaks: analysers.map((a) => {
				const bins = new Float32Array(a.frequencyBinCount);
				a.getFloatFrequencyData(bins);
				return Math.round((bins.indexOf(Math.max(...bins)) * ctx.sampleRate) / a.fftSize);
			})
		};
	});
	console.log(heard, await page.getByText('From PC to ear').innerText());
	if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });
	const [left, right] = heard.peaks;
	if (Math.abs(left - 440) > 10 || Math.abs(right - 880) > 10) throw new Error('wrong sound');

	if (process.env.RESTART) {
		console.log('waiting for server restart');
		await page.getByText('Reconnecting').waitFor({ timeout: 25000 });
		console.log('lost');
		await page.getByText('Playing', { exact: true }).waitFor({ timeout: 25000 });
		console.log('playing again');
	}
	await page.getByRole('button', { name: 'Stop' }).click();
	await page.getByText('Off', { exact: true }).waitFor();
	console.log('ok');
} finally {
	await browser.close();
	try { process.platform === 'win32' ? tone.kill() : process.kill(-tone.pid); } catch {}
}
