import { connection, exchange, RECOVER_MS, report, WrongSecret } from '#lib/webrtc.ts';

const RETRY_MS = 2000;

/** Lends the phone's microphone to the PC. */
export class Microphone {
	status = $state<'off' | 'connecting' | 'on'>('off');
	error = $state('');

	#stream: MediaStream | null = null;
	#pc: RTCPeerConnection | null = null;
	#retry: ReturnType<typeof setTimeout> | undefined;
	#timeout: ReturnType<typeof setTimeout> | undefined;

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
			this.error = denied ? 'The microphone is blocked. Allow it for this page and for the browser app.' : String(e);
			report(`microphone: ${e}, secure page: ${isSecureContext}`);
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
		const pc = connection();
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
			clearTimeout(this.#timeout);
			if (pc.connectionState === 'connected') {
				this.status = 'on';
				this.error = '';
			} else if (pc.connectionState === 'disconnected') {
				this.#timeout = setTimeout(() => lost('Connection lost'), RECOVER_MS);
			} else if (pc.connectionState === 'failed') {
				lost('Connection lost');
			}
		};
		try {
			pc.addTransceiver(stream.getAudioTracks()[0], { direction: 'sendonly', streams: [stream] });
			const answer = await exchange(pc, '/microphone');
			if (isCurrent()) await pc.setRemoteDescription(answer);
		} catch (e) {
			if (e instanceof WrongSecret && isCurrent()) {
				this.stop(); // trying again can't help
				this.error = e.message;
			} else lost(e instanceof Error ? e.message : String(e));
		}
	}

	#disconnect() {
		clearTimeout(this.#retry);
		clearTimeout(this.#timeout);
		const pc = this.#pc;
		this.#pc = null;
		pc?.close();
	}
}
