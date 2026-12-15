<script>
	/**
	 * Which sensors the AGENT says drove its score: its own split, not the input's
	 * deviation. An agent fitted with sensor attribution (Stage 4's
	 * `--sensor-attribution`) returns a `sensor_score_<tag>` per tag, adding up to
	 * the score minus 1; each bar is a tag's share of that.
	 *
	 * Two readings. The EPISODE (open, else the latest) adds its windows up, the
	 * way Stage 9b reads a faulty run, and is the one to act on. The LATEST WINDOW
	 * moves every 24 minutes and says little under the threshold, where there is
	 * almost nothing above 1 to split.
	 */
	import { EmptyState } from '@archetypeai/ds-ui-svelte-console/primitives/empty-state';
	import { CHANNEL_META } from '$lib/stores/tep.svelte.js';
	import { SCORE_META } from '$lib/scores.js';
	import { cn } from '$lib/utils';

	/** @type {{tep: any, class?: string}} */
	let { tep, class: className = '' } = $props();
	const s = $derived(tep.state);

	/** How many tags each reading shows: five each keeps both readings in the
	 *  plant view's slot on a laptop screen, with no scrolling. */
	const SHOW = 5;

	const episode = $derived(s.detections.at(-1));
	const latest = $derived(s.scores.at(-1));

	/** @param {{channel:string, share:number}[] | undefined} split */
	function rows(split) {
		return (split ?? []).slice(0, SHOW).map((r) => {
			const [label, unit] = CHANNEL_META[r.channel] ?? [r.channel, ''];
			return { ...r, label, unit };
		});
	}
	const episodeRows = $derived(rows(episode?.top));
	const windowRows = $derived(rows(s.sensors));
	const fmtH = (/** @type {number} */ h) => `${h.toFixed(1)} h`;
</script>

{#snippet bars(/** @type {ReturnType<typeof rows>} */ list, /** @type {string} */ color)}
	<div class="flex flex-col gap-1">
		{#each list as r (r.channel)}
			<div class="flex items-center gap-2">
				<span class="w-40 shrink-0 truncate text-xs text-foreground" title={r.channel}
					>{r.label}</span
				>
				<span class="w-16 shrink-0 font-mono text-2xs text-muted-foreground">{r.channel}</span>
				<div class="h-2 min-w-0 flex-1 rounded-sm bg-muted">
					<div
						class="h-2 rounded-sm"
						style="width: {Math.max(0, Math.min(1, r.share)) * 100}%; background: {r.share > 0
							? color
							: 'transparent'}"
					></div>
				</div>
				<span class="w-12 shrink-0 text-right font-mono text-xs tabular-nums"
					>{(r.share * 100).toFixed(0)}%</span
				>
			</div>
		{/each}
	</div>
{/snippet}

<div class={cn('flex min-h-0 flex-col gap-4 overflow-y-auto', className)}>
	{#if !s.attribution}
		<EmptyState variant="list"
			>This agent returns no sensor scores. Fit it with <code>--sensor-attribution</code> in Stage
			4 to see which sensors drive each score.</EmptyState
		>
	{:else}
		<div>
			<div class="mb-1.5 flex items-baseline gap-2">
				<span class="font-mono text-2xs text-muted-foreground uppercase">
					{#if episode}
						Episode from {fmtH(episode.hours)}{episode.closed ? '' : ' · open'} · {episode.windows} windows
					{:else}
						Episode
					{/if}
				</span>
				<span class="h-px flex-1 bg-separator"></span>
			</div>
			{#if episodeRows.length}
				{@render bars(episodeRows, SCORE_META.anomaly.color)}
			{:else}
				<p class="text-xs text-muted-foreground">
					No detection yet: an episode opens when three windows in a row cross the threshold.
				</p>
			{/if}
		</div>

		<div>
			<div class="mb-1.5 flex items-baseline gap-2">
				<span class="font-mono text-2xs text-muted-foreground uppercase">
					Latest window{latest ? ` · ${fmtH(latest.hours)} · score ${latest.score.toFixed(2)}` : ''}
				</span>
				<span class="h-px flex-1 bg-separator"></span>
			</div>
			{#if windowRows.length}
				{@render bars(windowRows, latest?.over ? SCORE_META.anomaly.color : SCORE_META.elevated.color)}
			{:else}
				<p class="text-xs text-muted-foreground">Nothing above 1 to split in this window.</p>
			{/if}
		</div>
	{/if}
</div>
