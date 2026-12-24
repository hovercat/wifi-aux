<script lang="ts">
	import { onMount } from 'svelte';
	import { Microphone } from '#lib/microphone.svelte.ts';
	import { Receiver, type Status } from '#lib/receiver.svelte.ts';
	import { isPublic, report } from '#lib/webrtc.ts';

	const labels: Record<Status, string> = {
		off: 'Off',
		connecting: 'Connecting…',
		playing: 'Playing',
		lost: 'Reconnecting…'
	};

	let audio: HTMLAudioElement;
	let receiver = $state.raw<Receiver>();
	const microphone = new Microphone();
	let mayLendMicrophone = $state(true);
	let buffer = $state(60);
	let headphones = $state(200);
	let status = $derived(receiver?.status ?? 'off');

	onMount(() => {
		mayLendMicrophone = !isPublic();
		buffer = Number(localStorage.getItem('buffer') ?? buffer);
		headphones = Number(localStorage.getItem('headphones') ?? headphones);
		const r = new Receiver(audio, buffer, headphones);
		receiver = r;
		if ('mediaSession' in navigator) {
			navigator.mediaSession.metadata = new MediaMetadata({ title: 'PC sound', artist: 'wifi-aux' });
			navigator.mediaSession.setActionHandler('play', () => r.start());
			navigator.mediaSession.setActionHandler('pause', () => {
				report('paused by the phone or its media buttons');
				r.stop();
			});
		}
		if (mayAutoplay()) r.start();
		return () => {
			r.stop();
			microphone.stop();
		};
	});

	/** Firefox can tell in advance. Elsewhere trying is the only way to find out. */
	function mayAutoplay(): boolean {
		const { getAutoplayPolicy } = navigator as Navigator & { getAutoplayPolicy?: (type: string) => string };
		return !getAutoplayPolicy || getAutoplayPolicy.call(navigator, 'mediaelement') === 'allowed';
	}

	function toggle() {
		if (status === 'off') receiver?.start();
		else receiver?.stop();
	}

	function toggleMicrophone() {
		if (microphone.status !== 'off') microphone.stop();
		else microphone.start();
	}

	function saveBuffer() {
		localStorage.setItem('buffer', String(buffer));
		if (receiver) receiver.bufferMs = buffer;
	}

	function saveHeadphones() {
		localStorage.setItem('headphones', String(headphones));
		if (receiver) receiver.headphoneMs = headphones;
	}
</script>

<!-- Scanning a new QR code only changes the part after the #, which doesn't reload the page by itself. -->
<svelte:window onhashchange={() => location.reload()} />
<svelte:document onvisibilitychange={() => document.hidden || receiver?.wake()} />

<svelte:head><title>wifi-aux</title></svelte:head>

<audio bind:this={audio}></audio>

<main class="flex min-h-dvh flex-col items-center justify-center gap-10 bg-neutral-950 p-6 text-neutral-100">
	<button
		onclick={toggle}
		disabled={!receiver}
		class={[
			'size-52 rounded-full text-3xl font-semibold transition-colors focus-visible:outline-4 focus-visible:outline-offset-4 focus-visible:outline-white',
			status === 'off' ? 'bg-pink-500 text-neutral-950' : 'bg-neutral-800 text-neutral-100'
		]}
	>
		{status === 'off' ? 'Start' : 'Stop'}
	</button>

	<div class="h-14 text-center" role="status">
		<p class="text-xl">{labels[status]}</p>
		{#if receiver?.error}
			<p class="text-neutral-400">{receiver.error}</p>
		{/if}
	</div>

	{#if mayLendMicrophone}
		<div class="flex w-full max-w-sm flex-col gap-3">
			<button
				onclick={toggleMicrophone}
				aria-pressed={microphone.status !== 'off'}
				class={[
					'rounded-full px-6 py-4 text-lg font-semibold transition-colors focus-visible:outline-4 focus-visible:outline-offset-4 focus-visible:outline-white',
					microphone.status === 'off' ? 'bg-neutral-800 text-neutral-100' : 'bg-pink-500 text-neutral-950'
				]}
			>
				{microphone.status === 'off' ? 'Use phone as microphone' : 'Turn microphone off'}
			</button>
			<span class="text-sm text-neutral-400" role="status">
				{#if microphone.error}
					{microphone.error}
				{:else if microphone.status === 'on'}
					The PC hears you.
				{:else if microphone.status === 'connecting'}
					Waiting for your permission or the PC…
				{:else}
					Microphone is off.
				{/if}
			</span>
		</div>
	{/if}

	<label class="flex w-full max-w-sm flex-col gap-3">
		<span class="flex justify-between">
			<span>Buffer</span>
			<span class="tabular-nums">{buffer} ms</span>
		</span>
		<input type="range" min="0" max="500" step="10" bind:value={buffer} onchange={saveBuffer} class="h-8 accent-pink-500" />
		<span class="text-sm text-neutral-400">
			Raise it if the sound stutters.
			{#if receiver?.delay != null}Measured: {receiver.delay} ms.{/if}
		</span>
	</label>

	<label class="flex w-full max-w-sm flex-col gap-3">
		<span class="flex justify-between">
			<span>Headphone delay</span>
			<span class="tabular-nums">{headphones} ms</span>
		</span>
		<input type="range" min="0" max="800" step="10" bind:value={headphones} onchange={saveHeadphones} class="h-8 accent-pink-500" />
		<span class="text-sm text-neutral-400">Raise it if the sound comes after the picture, lower it if before.</span>
	</label>
</main>
