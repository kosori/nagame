import { thumbHashToDataURL } from 'thumbhash';

/**
 * Decode a base64 ThumbHash (#8 preview sidecar) to a tiny placeholder
 * data URL shown behind the real derivative while it loads. Invalid or
 * missing hashes degrade to no placeholder instead of throwing.
 */
export function thumbhashDataUrl(
	b64: string | null | undefined
): string | undefined {
	if (!b64) {
		return undefined;
	}
	try {
		const binary = atob(b64);
		const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
		return thumbHashToDataURL(bytes);
	} catch {
		return undefined;
	}
}
