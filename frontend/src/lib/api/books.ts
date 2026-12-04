import { request } from './client';

export interface BookMetadata {
	title: string;
	authors: string[];
	publisher: string;
	published_date: string;
	description: string;
	language: string;
	categories: string[];
	cover_url: string;
	average_rating: number | null;
	ratings_count: number;
	source: string;
	source_url: string;
}

export interface BookLookupResponse {
	isbn: string;
	book: BookMetadata | null;
	duplicates: Array<{ id: string; name: string }>;
}

export const books = {
	lookup: (isbn: string, signal?: AbortSignal) =>
		request<BookLookupResponse>(`/books/lookup?isbn=${encodeURIComponent(isbn)}`, { signal }),
	attachCover: (itemId: string, isbn: string, signal?: AbortSignal) =>
		request<{ attached: boolean }>(
			`/books/${encodeURIComponent(itemId)}/cover?isbn=${encodeURIComponent(isbn)}`,
			{ method: 'POST', signal }
		),
};
