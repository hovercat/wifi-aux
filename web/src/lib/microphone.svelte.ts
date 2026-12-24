import { exchange } from '#lib/webrtc.ts';

const RETRY_MS = 2000;

/** Lends the phone's microphone to the PC. */
export class Microphone {
	status = $state<'off' | 'connecting' | 'on'>('off');
	error = $state('');

	#stream: MediaStream | null = null;
	#pc: RTCPeerConnection | null = null;
	#retry: ReturnType<typeof setTimeout> | undefined;

	/** Browsers only hand out the microphone on HTTPS, which the PC serves one port up. */
	static get securePage(): string | null {
		if (isSecureContext) return null;
		return `https://${location.hostname}:${Number(location.port) + 1}/`;
	}

	/** Makes the browser ask for permission. */
	async start() {
		this.stop();
		this.error = '';
		this.status = 'connecting';
		try {
			const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
			if (this.status !== 'connecting') return stream.getTracks().forEach((t) => t.stop());
			this.#stream = stream;
		} catch (e) {
			this.status = 'off';
			const denied = e instanceof Error && e.name === 'NotAllowedError';
			this.error = denied ? 'The browser may not use the microphone. Allow it in the site settings.' : String(e);
			return;
		}
		this.#connect(this.#stream);
	}

	stop() {
		this.#disconnect();
		this.#stream?.getTracks().forEach((track) => track.stop());
		this.#stream = null;
		this.status = 'off';
	}

	async #connect(stream: MediaStream) {
		this.#disconnect();
		this.status = 'connecting';
		const pc = new RTCPeerConnection();
		this.#pc = pc;
		const isCurrent = () => this.#pc === pc;
		const lost = (reason: string) => {
			if (!isCurrent()) return;
			this.#disconnect();
			this.status = 'connecting';
			this.error = reason;
			this.#retry = setTimeout(() => this.#connect(stream), RETRY_MS);
		};
		pc.onconnectionstatechange = () => {
			if (!isCurrent()) return;
			if (pc.connectionState === 'connected') {
				this.status = 'on';
				this.error = '';
			} else if (pc.connectionState === 'disconnected' || pc.connectionState === 'failed') {
				lost('Connection lost');
			}
		};
		try {
			pc.addTransceiver(stream.getAudioTracks()[0], { direction: 'sendonly', streams: [stream] });
			const answer = await exchange(pc, '/microphone');
			if (isCurrent()) await pc.setRemoteDescription(answer);
		} catch (e) {
			lost(e instanceof Error ? e.message : String(e));
		}
	}

	#disconnect() {
		clearTimeout(this.#retry);
		const pc = this.#pc;
		this.#pc = null;
		pc?.close();
	}
}
