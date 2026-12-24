function iceGathered(pc: RTCPeerConnection): Promise<void> {
	return new Promise((resolve) => {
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
	const response = await fetch(path, {
		method: 'POST',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify(pc.localDescription)
	});
	if (!response.ok) throw new Error(`PC answered ${response.status}`);
	return response.json();
}

/** Shows a problem in the PC's terminal, since phones hide their console. */
export function report(problem: string) {
	fetch('/problem', { method: 'POST', body: `${problem} (${navigator.userAgent})` }).catch(() => {});
}
