<script lang="ts">
	import { onMount } from 'svelte';
	import { Receiver, type Status } from '#lib/receiver.svelte.ts';

	const labels: Record<Status, string> = {
		off: 'Off',
		connecting: 'Connecting…',
		playing: 'Playing',
		lost: 'Reconnecting…'
	};

	let audio: HTMLAudioElement;
	let receiver = $state.raw<Receiver>();
	let buffer = $state(60);
	let headphones = $state(200);
	let status = $derived(receiver?.status ?? 'off');

	onMount(() => {
		buffer = Number(localStorage.getItem('buffer') ?? buffer);
		headphones = Number(localStorage.getItem('headphones') ?? headphones);
		const r = new Receiver(audio, buffer, headphones);
		receiver = r;
		if ('mediaSession' in navigator) {
			navigator.mediaSession.metadata = new MediaMetadata({ title: 'PC sound', artist: 'weeb-dongle' });
			navigator.mediaSession.setActionHandler('play', () => r.start());
			navigator.mediaSession.setActionHandler('pause', () => r.stop());
		}
		return () => r.stop();
	});

	function toggle() {
		if (status === 'off') receiver?.start();
		else receiver?.stop();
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

<svelte:head><title>weeb-dongle</title></svelte:head>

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
