export type Status = 'off' | 'connecting' | 'playing' | 'lost';

const RETRY_MS = 2000;
const TIMEOUT_MS = 8000;
/** Smaller changes are not worth making the video jump. */
const DELAY_STEP_MS = 25;

/** Browsers decode Opus as mono unless the receiver asks for stereo. */
function askForStereo(sdp: string): string {
	const payload = sdp.match(/a=rtpmap:(\d+) opus\/48000/i)?.[1];
	return payload ? sdp.replace(`a=fmtp:${payload} `, `a=fmtp:${payload} stereo=1;`) : sdp;
}

function iceGathered(pc: RTCPeerConnection): Promise<void> {
	return new Promise((resolve) => {
		const check = () => pc.iceGatheringState === 'complete' && resolve();
		pc.addEventListener('icegatheringstatechange', check);
		check();
	});
}

export class Receiver {
	status = $state<Status>('off');
	error = $state('');
	/** Time the sound waits in the phone's buffer, in ms. */
	delay = $state<number | null>(null);

	#audio: HTMLAudioElement;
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
		this.#connect();
	}

	stop() {
		this.#disconnect();
		this.status = 'off';
	}

	async #connect() {
		this.#disconnect();
		this.status = this.status === 'lost' ? 'lost' : 'connecting';
		const pc = new RTCPeerConnection();
		this.#pc = pc;
		const isCurrent = () => this.#pc === pc;

		pc.ontrack = ({ track }) => {
			this.#applyBuffer();
			this.#audio.srcObject = new MediaStream([track]);
			this.#audio.play().catch((e: Error) => {
				if (!isCurrent() || e.name === 'AbortError') return;
				this.stop();
				this.error = e.message;
			});
		};
		pc.onconnectionstatechange = () => {
			if (!isCurrent()) return;
			if (pc.connectionState === 'connected') {
				clearTimeout(this.#timeout);
				this.status = 'playing';
				this.error = '';
				this.#watchDelay(pc);
			} else if (pc.connectionState === 'disconnected' || pc.connectionState === 'failed') {
				this.#lost('Connection lost');
			}
		};
		this.#timeout = setTimeout(() => this.#lost('No answer from the PC'), TIMEOUT_MS);

		try {
			pc.addTransceiver('audio', { direction: 'recvonly' });
			const offer = await pc.createOffer();
			await pc.setLocalDescription({ type: 'offer', sdp: askForStereo(offer.sdp ?? '') });
			await iceGathered(pc);
			const response = await fetch('/offer', {
				method: 'POST',
				headers: { 'content-type': 'application/json' },
				body: JSON.stringify(pc.localDescription)
			});
			if (!response.ok) throw new Error(`PC answered ${response.status}`);
			const answer = await response.json();
			if (isCurrent()) await pc.setRemoteDescription(answer);
		} catch (e) {
			if (isCurrent()) this.#lost(e instanceof Error ? e.message : String(e));
		}
	}

	#lost(reason: string) {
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
		fetch('/delay', {
			method: 'POST',
			headers: { 'content-type': 'application/json' },
			body: JSON.stringify({ ms })
		}).catch(() => (this.#announced = null));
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
