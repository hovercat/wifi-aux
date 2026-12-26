/** Same in server.py. */
const STUN = 'stun:stun.cloudflare.com:3478';
/** A blocked STUN server must not hold up the addresses that are already known. */
const GATHER_MS = 3000;
/** WebRTC often recovers from a gap by itself, much faster than a new connection. */
export const RECOVER_MS = 15000;

/** `server.py --public` puts secrets into its links, in capitals in the QR codes. Without it there is none. */
function secret(): string {
	return location.hash.slice(1);
}

/** Did the page come over the internet? */
export function isPublic(): boolean {
	return secret() !== '' && !secret().toLowerCase().startsWith('wifi-');
}

export class WrongSecret extends Error {
	constructor() {
		super('This link no longer works. Scan the new QR code on the PC.');
	}
}

export function connection(): RTCPeerConnection {
	return new RTCPeerConnection({ iceServers: isPublic() ? [{ urls: STUN }] : [] });
}

export async function post(path: string, body: unknown, keepalive = false): Promise<Response> {
	const headers: Record<string, string> = { 'content-type': 'application/json' };
	if (secret()) headers.authorization = `Bearer ${secret()}`;
	const response = await fetch(path, { method: 'POST', headers, body: JSON.stringify(body), keepalive });
	if (response.status === 401) throw new WrongSecret();
	if (!response.ok) throw new Error(`PC answered ${response.status}`);
	return response;
}

function iceGathered(pc: RTCPeerConnection): Promise<void> {
	return new Promise((resolve) => {
		setTimeout(resolve, GATHER_MS);
		const check = () => pc.iceGatheringState === 'complete' && resolve();
		pc.addEventListener('icegatheringstatechange', check);
		check();
	});
}

/** Sends the offer to the PC and returns its answer. */
export async function exchange(
	pc: RTCPeerConnection,
	path: string,
	adjust = (sdp: string) => sdp
): Promise<RTCSessionDescriptionInit> {
	const offer = await pc.createOffer();
	await pc.setLocalDescription({ type: 'offer', sdp: adjust(offer.sdp ?? '') });
	await iceGathered(pc);
	return (await post(path, pc.localDescription)).json();
}

/** Shows a problem in the PC's terminal, since phones hide their console. */
export function report(problem: string) {
	const screen = document.hidden ? 'in the background' : 'on screen';
	post('/problem', `${problem}, page ${screen} (${navigator.userAgent})`, true).catch(() => {});
}
