const SECONDS = 10;
const RATE = 8000;
/** Too deep and quiet to hear, but Firefox ignores complete silence. */
const HZ = 30;
const LEVEL_DB = -50;

function quietWav(): Blob {
	const size = SECONDS * RATE * 2;
	const view = new DataView(new ArrayBuffer(44 + size));
	const text = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
	text(0, 'RIFF');
	view.setUint32(4, 36 + size, true);
	text(8, 'WAVEfmt ');
	view.setUint32(16, 16, true);
	view.setUint16(20, 1, true); // PCM
	view.setUint16(22, 1, true); // mono
	view.setUint32(24, RATE, true);
	view.setUint32(28, RATE * 2, true);
	view.setUint16(32, 2, true);
	view.setUint16(34, 16, true);
	text(36, 'data');
	view.setUint32(40, size, true);
	const peak = 32767 * 10 ** (LEVEL_DB / 20);
	for (let i = 0; i < SECONDS * RATE; i++) {
		view.setInt16(44 + i * 2, Math.round(peak * Math.sin((2 * Math.PI * HZ * i) / RATE)), true);
	}
	return new Blob([view], { type: 'audio/wav' });
}

/**
 * Android cuts a browser off the network seconds after the screen goes off, unless it plays music.
 * Live sound doesn't count as music, so this loops a file next to it.
 */
export class KeepAlive {
	#audio = new Audio();

	start() {
		if (!this.#audio.src) {
			this.#audio.src = URL.createObjectURL(quietWav());
			this.#audio.loop = true;
		}
		this.#audio.play().catch(() => {}); // not allowed before the first tap
	}

	stop() {
		this.#audio.pause();
	}
}
