<script lang="ts">
	import { onDestroy } from 'svelte';
	import {
		books,
		items,
		locations,
		tags,
		type BookLookupResponse,
		type Location,
		type Tag,
	} from '$lib/api';
	import Button from '$lib/components/Button.svelte';
	import Camera from '@lucide/svelte/icons/camera';
	import Search from '@lucide/svelte/icons/search';
	import LoaderCircle from '@lucide/svelte/icons/loader-circle';
	import CircleAlert from '@lucide/svelte/icons/circle-alert';
	import BookOpen from '@lucide/svelte/icons/book-open';
	import Check from '@lucide/svelte/icons/check';
	import X from '@lucide/svelte/icons/x';
	import { BrowserMultiFormatReader } from '@zxing/browser';
	import { BarcodeFormat } from '@zxing/library';
	import { showToast } from '$lib/stores/ui.svelte';

	let isbn = $state('');
	let lookup = $state<BookLookupResponse | null>(null);
	let locationsList = $state<Location[]>([]);
	let tagsList = $state<Tag[]>([]);
	let locationId = $state('');
	let loading = $state(false);
	let saving = $state(false);
	let error = $state('');
	let cameraOpen = $state(false);
	let video = $state<HTMLVideoElement | undefined>();
	let scannerControls: { stop: () => void } | null = null;
	let title = $state('');
	let author = $state('');
	let language = $state('');
	let childrenStatus = $state<'unknown' | 'yes' | 'no'>('unknown');
	let ageRange = $state('');

	async function loadChoices() {
		try {
			const [tree, availableTags] = await Promise.all([locations.tree(), tags.list()]);
			const flatten = (nodes: Location[], prefix = ''): Location[] =>
				nodes.flatMap((node) => {
					const path = prefix ? `${prefix} / ${node.name}` : node.name;
					return [{ ...node, name: path }, ...flatten(node.children ?? [], path)];
				});
			locationsList = flatten(tree);
			tagsList = availableTags;
		} catch {
			// Intake remains usable if optional location/tag suggestions are unavailable.
		}
	}

	void loadChoices();

	function normalize(value: string) {
		return value.replace(/[\s-]/g, '').toUpperCase();
	}

	async function lookupIsbn() {
		loading = true;
		error = '';
		lookup = null;
		title = '';
		author = '';
		language = '';
		childrenStatus = 'unknown';
		ageRange = '';
		try {
			lookup = await books.lookup(isbn.trim());
			if (lookup.book) {
				title = lookup.book.title || '';
				author = lookup.book.authors.join(', ');
				language = lookup.book.language || '';
				const topics = [...lookup.book.categories, lookup.book.description].join(' ').toLowerCase();
				childrenStatus = /children|juvenile|picture book|young adult/.test(topics)
					? 'yes'
					: 'unknown';
				if (!lookup.book.categories.length && !lookup.book.description) childrenStatus = 'unknown';
				ageRange = /young adult/.test(topics)
					? '12–18 (Vorschlag)'
					: /picture book/.test(topics)
						? '3–6 (Vorschlag)'
						: childrenStatus === 'yes'
							? '6–12 (Vorschlag)'
							: '';
			} else {
				error =
					'Keine passenden Verlagsdaten gefunden. Titel und Autor kannst du manuell eintragen.';
			}
		} catch (cause) {
			error = cause instanceof Error ? cause.message : 'ISBN konnte nicht gesucht werden.';
		}
		loading = false;
	}

	async function startCamera() {
		error = '';
		try {
			cameraOpen = true;
			await new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)));
			if (!video) return;
			const reader = new BrowserMultiFormatReader();
			scannerControls = await reader.decodeFromConstraints(
				{ video: { facingMode: { ideal: 'environment' } }, audio: false },
				video,
				(result) => {
					if (result?.getBarcodeFormat() !== BarcodeFormat.EAN_13) return;
					const code = result.getText();
					if (!/^97[89]\d{10}$/.test(code)) return;
					isbn = code;
					stopCamera();
					void lookupIsbn();
				}
			);
		} catch {
			error = 'Kamerazugriff fehlgeschlagen. ISBN bitte manuell eingeben.';
			stopCamera();
		}
	}

	function stopCamera() {
		cameraOpen = false;
		scannerControls?.stop();
		scannerControls = null;
	}

	function suggestedTagIds() {
		const languageAliases: string[] = [];
		const commonLanguageAliases: Record<string, string[]> = {
			de: ['deutsch', 'german'],
			en: ['english', 'englisch'],
			fr: ['français', 'french'],
			es: ['español', 'spanish'],
			it: ['italienisch', 'italian'],
			nl: ['nederlands', 'dutch', 'niederländisch'],
		};
		let languageCode = '';
		if (language) {
			languageCode = language.toLowerCase();
			languageAliases.push(...(commonLanguageAliases[languageCode] ?? []));
			try {
				const localizedName = new Intl.DisplayNames(['de'], { type: 'language' })
					.of(languageCode)
					?.toLowerCase();
				if (localizedName && localizedName !== languageCode) languageAliases.push(localizedName);
			} catch {
				// Use the provider's language code if the browser lacks DisplayNames.
			}
		}
		const otherHints = childrenStatus === 'yes' ? ['children', 'kinder'] : [];
		const ageMatch = ageRange
			.match(/\d+\s*[–-]\s*\d+/)?.[0]
			.replace(/\s/g, '')
			.replace('–', '-');
		if (ageMatch) otherHints.push(ageMatch);
		return tagsList
			.filter((tag) => {
				const name = tag.name.toLowerCase();
				const tokens = name.split(/[^a-z0-9]+/);
				const codeMatches = languageCode
					? name === languageCode ||
						name.includes(`language:${languageCode}`) ||
						tokens.includes(languageCode)
					: false;
				return (
					codeMatches ||
					languageAliases.some((alias) => name.includes(alias)) ||
					otherHints.some((hint) => name.includes(hint))
				);
			})
			.map((tag) => tag.id);
	}

	async function saveBook() {
		if (!lookup || !title.trim() || !locationId) return;
		if (lookup.duplicates.length) {
			error = 'Mögliche Dublette gefunden. Bitte erst prüfen und den bestehenden Eintrag öffnen.';
			return;
		}
		saving = true;
		error = '';
		try {
			const rating = lookup.book?.average_rating;
			const description = [
				lookup.book?.description,
				lookup.book?.publisher ? `Verlag: ${lookup.book.publisher}` : '',
				lookup.book?.published_date ? `Erscheinungsdatum: ${lookup.book.published_date}` : '',
				lookup.book?.source_url ? `Metadaten: ${lookup.book.source_url}` : '',
				lookup.book?.ratings_count && rating !== null && rating !== undefined
					? `Google Books: ${rating}/5 (${lookup.book.ratings_count} Bewertungen)`
					: '',
			]
				.filter(Boolean)
				.join('\n\n');
			const result = await items.create({
				location_id: locationId,
				items: [
					{
						name: title.trim(),
						quantity: 1,
						description,
						tag_ids: suggestedTagIds(),
						custom_fields: {
							ISBN: normalize(lookup.isbn),
							Autor: author.trim(),
							Verlag: lookup.book?.publisher || '',
							Sprache: language || '',
							Kinderbuch:
								childrenStatus === 'yes' ? 'Ja' : childrenStatus === 'no' ? 'Nein' : 'Unbekannt',
							Altersempfehlung: ageRange,
							'Bewertung Google Books':
								rating === null || rating === undefined
									? ''
									: `${rating}/5 (${lookup.book?.ratings_count ?? 0})`,
						},
					},
				],
			});
			if (result.created.length) {
				const createdId = result.created[0]?.id;
				let coverFailed = false;
				if (createdId && lookup.book?.cover_url) {
					try {
						await books.attachCover(createdId, lookup.isbn);
					} catch {
						coverFailed = true;
					}
				}
				showToast(
					coverFailed
						? `„${title}“ gespeichert; das Cover konnte nicht angehängt werden.`
						: `„${title}“ wurde in Homebox gespeichert.`,
					coverFailed ? 'warning' : 'success'
				);
				lookup = null;
				isbn = '';
				title = '';
				author = '';
				language = '';
				childrenStatus = 'unknown';
				ageRange = '';
			} else {
				error = result.errors.join(' ') || 'Homebox hat den Eintrag nicht gespeichert.';
			}
		} catch (cause) {
			error = cause instanceof Error ? cause.message : 'Speichern fehlgeschlagen.';
		}
		saving = false;
	}

	onDestroy(stopCamera);
</script>

<svelte:head>
	<title>Bücher erfassen · Homebox Companion</title>
	<meta
		name="description"
		content="Bücher per ISBN scannen und nach Prüfung in Homebox speichern."
	/>
</svelte:head>

<div class="mx-auto max-w-2xl pb-24">
	<div class="mb-6 flex items-center gap-3">
		<div class="rounded-xl bg-primary-500/10 p-3 text-primary-400"><BookOpen size={24} /></div>
		<div>
			<h1 class="text-h2 text-neutral-100">Bücher erfassen</h1>
			<p class="text-body-sm text-neutral-400">ISBN scannen, Angaben prüfen, dann speichern.</p>
		</div>
	</div>

	<section class="space-y-4 rounded-2xl border border-neutral-800 bg-neutral-900/70 p-4">
		<div class="flex gap-2">
			<input
				class="input min-w-0 flex-1"
				bind:value={isbn}
				placeholder="ISBN-10 oder ISBN-13"
				aria-label="ISBN"
				onkeydown={(event) => event.key === 'Enter' && lookupIsbn()}
			/>
			<Button variant="primary" disabled={!isbn.trim() || loading} onclick={lookupIsbn}>
				{#if loading}<LoaderCircle class="animate-spin" size={18} />{:else}<Search
						size={18}
					/>{/if}<span>Suchen</span>
			</Button>
		</div>
		<Button variant="secondary" full onclick={cameraOpen ? stopCamera : startCamera}>
			{#if cameraOpen}<X size={18} /><span>Scan beenden</span>{:else}<Camera size={18} /><span
					>Barcode mit Kamera scannen</span
				>{/if}
		</Button>
		{#if cameraOpen}<video
				bind:this={video}
				class="aspect-video w-full rounded-xl bg-black object-cover"
				playsinline
				muted
				aria-label="Kamera für ISBN-Barcode"
			/>{/if}
	</section>

	{#if error}<div
			class="mt-4 flex gap-2 rounded-xl border border-warning/30 bg-warning/10 p-3 text-body-sm text-warning-500"
		>
			<CircleAlert size={18} class="shrink-0" /><span>{error}</span>
		</div>{/if}

	{#if lookup}
		{#if lookup.duplicates.length}
			<div class="mt-4 rounded-xl border border-error-500/30 bg-error-500/10 p-4 text-neutral-100">
				<strong>Mögliche Dublette</strong>
				<ul class="mt-2 list-inside list-disc text-body-sm text-neutral-300">
					{#each lookup.duplicates as duplicate}<li>{duplicate.name}</li>{/each}
				</ul>
				<p class="mt-2 text-caption text-neutral-400">
					Es wird nichts angelegt, solange diese ISBN bereits gefunden wird.
				</p>
			</div>
		{:else}
			<section class="mt-4 space-y-4 rounded-2xl border border-neutral-800 bg-neutral-900/70 p-4">
				<h2 class="text-h3 text-neutral-100">Bitte Angaben prüfen</h2>
				{#if lookup.book?.cover_url}<img
						src={lookup.book.cover_url}
						alt="Cover von {title}"
						class="mx-auto max-h-56 rounded-lg object-contain"
						referrerpolicy="no-referrer"
					/>{/if}
				{#if lookup.book}<p class="text-caption text-neutral-400">
						Quelle: <a
							class="text-primary-400 underline"
							href={lookup.book.source_url}
							target="_blank"
							rel="noreferrer">{lookup.book.source}</a
						>{#if lookup.book.average_rating !== null}
							· {lookup.book.average_rating}/5 ({lookup.book.ratings_count}){/if}
					</p>{/if}
				<label class="block text-body-sm text-neutral-300"
					>Titel<input class="input mt-1 w-full" bind:value={title} /></label
				>
				<label class="block text-body-sm text-neutral-300"
					>Autor:innen<input class="input mt-1 w-full" bind:value={author} /></label
				>
				<label class="block text-body-sm text-neutral-300"
					>Lagerort<select class="input mt-1 w-full" bind:value={locationId}
						><option value="">Bitte auswählen</option>{#each locationsList as location}<option
								value={location.id}>{location.name}</option
							>{/each}</select
					></label
				>
				<label class="block text-body-sm text-neutral-300"
					>Sprache<input
						class="input mt-1 w-full"
						bind:value={language}
						placeholder="z. B. de"
					/></label
				>
				<label class="block text-body-sm text-neutral-300"
					>Zielgruppe<select class="input mt-1 w-full" bind:value={childrenStatus}>
						<option value="unknown">Unbekannt / bitte prüfen</option>
						<option value="yes">Kinderbuch</option>
						<option value="no">Kein Kinderbuch</option>
					</select></label
				>
				<label class="block text-body-sm text-neutral-300"
					>Altersempfehlung<input
						class="input mt-1 w-full"
						bind:value={ageRange}
						placeholder="Bitte prüfen/eintragen"
					/></label
				>
				<p class="text-caption text-neutral-500">
					Vorschläge werden als Homebox-Felder gespeichert. Tags werden nur zugeordnet, wenn
					passende Tags in Homebox bereits existieren. Ein verfügbares Cover wird nach deiner
					Bestätigung als Bild angehängt.
				</p>
				<Button
					variant="primary"
					full
					disabled={saving || !title.trim() || !locationId}
					onclick={saveBook}
					>{#if saving}<LoaderCircle class="animate-spin" size={18} />{:else}<Check
							size={18}
						/>{/if}<span>{saving ? 'Wird gespeichert…' : 'Prüfen und in Homebox speichern'}</span
					></Button
				>
			</section>
		{/if}
	{/if}
</div>
