import { KeepAlive } from '#lib/keep-alive.ts';
import { connection, exchange, isPublic, post, RECOVER_MS, report, WrongSecret } from '#lib/webrtc.ts';

export type Status = 'off' | 'connecting' | 'playing' | 'lost';

const RETRY_MS = 2000;
const TIMEOUT_MS = 8000;
/** Over the internet, both sides first ask for their address. */
const PUBLIC_TIMEOUT_MS = 20000;
/** Smaller changes are not worth making the video jump. */
const DELAY_STEP_MS = 25;

/** Browsers decode Opus as mono unless the receiver asks for stereo. */
function askForStereo(sdp: string): string {
	const payload = sdp.match(/a=rtpmap:(\d+) opus\/48000/i)?.[1];
	return payload ? sdp.replace(`a=fmtp:${payload} `, `a=fmtp:${payload} stereo=1;`) : sdp;
}

export class Receiver {
	status = $state<Status>('off');
	error = $state('');
	/** Time the sound waits in the phone's buffer, in ms. */
	delay = $state<number | null>(null);

	#audio: HTMLAudioElement;
	#keepAlive = new KeepAlive();
	#bufferMs: number;
	#headphoneMs: number;
	#announced: number | null = null;
	#pc: RTCPeerConnection | null = null;
	#retry: ReturnType<typeof setTimeout> | undefined;
	#timeout: ReturnType<typeof setTimeout> | undefined;
	#stats: ReturnType<typeof setInterval> | undefined;

	constructor(audio: HTMLAudioElement, bufferMs: number, headphoneMs: number) {
		this.#audio = audio;
		this.#bufferMs = bufferMs;
		this.#headphoneMs = headphoneMs;
	}

	set bufferMs(ms: number) {
		this.#bufferMs = ms;
		this.#applyBuffer();
	}

	set headphoneMs(ms: number) {
		this.#headphoneMs = ms;
		this.#announced = null;
		this.#announceDelay();
	}

	start() {
		this.stop();
		this.error = '';
		this.#keepAlive.start();
		this.#connect();
	}

	/** Timers may sleep while the screen is off, so don't wait for them once it's on again. */
	wake() {
		if (this.status === 'lost') this.#connect();
	}

	stop() {
		this.#disconnect();
		this.#keepAlive.stop();
		this.status = 'off';
	}

	async #connect() {
		this.#disconnect();
		this.status = this.status === 'lost' ? 'lost' : 'connecting';
		const pc = connection();
		this.#pc = pc;
		const isCurrent = () => this.#pc === pc;

		pc.ontrack = ({ track }) => {
			this.#applyBuffer();
			this.#audio.srcObject = new MediaStream([track]);
			this.#audio.play().catch((e: Error) => {
				if (!isCurrent() || e.name === 'AbortError') return;
				this.stop();
				// Browsers may refuse to start sound before the first tap.
				if (e.name !== 'NotAllowedError') this.error = e.message;
			});
		};
		pc.onconnectionstatechange = () => {
			if (!isCurrent()) return;
			if (pc.connectionState === 'connected') {
				clearTimeout(this.#timeout);
				this.status = 'playing';
				this.error = '';
				this.#watchDelay(pc);
			} else if (pc.connectionState === 'disconnected') {
				this.error = 'Weak connection, waiting for sound…';
				clearTimeout(this.#timeout);
				this.#timeout = setTimeout(() => this.#lost('Connection lost'), RECOVER_MS);
			} else if (pc.connectionState === 'failed') {
				this.#lost('Connection lost');
			}
		};
		this.#timeout = setTimeout(
			() => this.#lost('No answer from the PC'),
			isPublic() ? PUBLIC_TIMEOUT_MS : TIMEOUT_MS
		);

		try {
			pc.addTransceiver('audio', { direction: 'recvonly' });
			const answer = await exchange(pc, '/offer', askForStereo);
			if (isCurrent()) await pc.setRemoteDescription(answer);
		} catch (e) {
			if (!isCurrent()) return;
			if (e instanceof WrongSecret) {
				this.stop(); // trying again can't help
				this.error = e.message;
			} else this.#lost(e instanceof Error ? e.message : String(e));
		}
	}

	#lost(reason: string) {
		if (this.status === 'playing') report(reason);
		this.#disconnect();
		this.status = 'lost';
		this.error = reason;
		this.#retry = setTimeout(() => this.#connect(), RETRY_MS);
	}

	#disconnect() {
		clearTimeout(this.#retry);
		clearTimeout(this.#timeout);
		clearInterval(this.#stats);
		this.delay = null;
		this.#announced = null;
		const pc = this.#pc;
		this.#pc = null;
		pc?.close();
		this.#audio.srcObject = null;
	}

	#applyBuffer() {
		for (const receiver of this.#pc?.getReceivers() ?? []) {
			if ('jitterBufferTarget' in receiver) receiver.jitterBufferTarget = this.#bufferMs;
		}
	}

	/** Lets the PC hold back the video until the sound is heard here. */
	#announceDelay() {
		if (this.delay === null) return;
		const ms = this.delay + this.#headphoneMs;
		if (this.#announced !== null && Math.abs(ms - this.#announced) < DELAY_STEP_MS) return;
		this.#announced = ms;
		post('/delay', { ms }).catch(() => (this.#announced = null));
	}

	#watchDelay(pc: RTCPeerConnection) {
		clearInterval(this.#stats);
		let lastDelay = 0;
		let lastCount = 0;
		this.#stats = setInterval(async () => {
			const report = await pc.getStats();
			if (this.#pc !== pc) return;
			for (const s of report.values()) {
				if (s.type !== 'inbound-rtp') continue;
				const count = s.jitterBufferEmittedCount - lastCount;
				if (count > 0) {
					this.delay = Math.round(((s.jitterBufferDelay - lastDelay) / count) * 1000);
					this.#announceDelay();
				}
				lastDelay = s.jitterBufferDelay;
				lastCount = s.jitterBufferEmittedCount;
			}
		}, 1000);
	}
}
