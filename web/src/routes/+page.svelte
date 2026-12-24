<script lang="ts">
	import { onMount } from 'svelte';
	import { Microphone } from '#lib/microphone.svelte.ts';
	import { Receiver, type Status } from '#lib/receiver.svelte.ts';

	const labels: Record<Status, string> = {
		off: 'Off',
		connecting: 'Connecting…',
		playing: 'Playing',
		lost: 'Reconnecting…'
	};

	let audio: HTMLAudioElement;
	let receiver = $state.raw<Receiver>();
	const microphone = new Microphone();
	let buffer = $state(60);
	let headphones = $state(200);
	let status = $derived(receiver?.status ?? 'off');

	onMount(() => {
		// The HTTP page sends the phone here when it wants the microphone, with its settings:
		// browsers store those per address.
		const { microphone: wantsMicrophone, ...settings } = Object.fromEntries(new URLSearchParams(location.search));
		if (wantsMicrophone) {
			for (const key of ['buffer', 'headphones']) {
				if (settings[key]) localStorage.setItem(key, settings[key]);
			}
			history.replaceState(null, '', '/');
		}
		buffer = Number(localStorage.getItem('buffer') ?? buffer);
		headphones = Number(localStorage.getItem('headphones') ?? headphones);
		const r = new Receiver(audio, buffer, headphones);
		receiver = r;
		if ('mediaSession' in navigator) {
			navigator.mediaSession.metadata = new MediaMetadata({ title: 'PC sound', artist: 'wifi-aux' });
			navigator.mediaSession.setActionHandler('play', () => r.start());
			navigator.mediaSession.setActionHandler('pause', () => r.stop());
		}
		// Sound second: browsers let it start without a tap once the microphone is on.
		(wantsMicrophone && !Microphone.securePage ? microphone.start() : Promise.resolve()).then(() => {
			if (r.status === 'off') r.start();
		});
		return () => {
			r.stop();
			microphone.stop();
		};
	});

	function toggle() {
		if (status === 'off') receiver?.start();
		else receiver?.stop();
	}

	function toggleMicrophone() {
		if (microphone.status !== 'off') microphone.stop();
		else if (Microphone.securePage) location.href = `${Microphone.securePage}?microphone=1&buffer=${buffer}&headphones=${headphones}`;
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
				Connecting…
			{:else}
				Off. The first time, your browser warns about the certificate: accept it, it comes from your PC.
			{/if}
		</span>
	</div>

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
