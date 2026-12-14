import { thumbHashToAverageRGBA } from 'thumbhash';

/**
 * Average color of a base64 ThumbHash (#8 preview sidecar) as a CSS rgb()
 * placeholder color shown behind the real derivative while it loads (#47).
 * Header-only decode (no per-pixel DCT, no PNG encode), so it costs
 * ~nothing per tile mount during fast scrolls. Invalid or missing hashes
 * degrade to no placeholder instead of throwing.
 */
export function thumbhashAverageColor(
	b64: string | null | undefined
): string | undefined {
	if (!b64) {
		return undefined;
	}
	try {
		const binary = atob(b64);
		const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
		if (bytes.length < 6) {
			return undefined;
		}
		const { r, g, b, a } = thumbHashToAverageRGBA(bytes);
		if (![r, g, b, a].every(Number.isFinite)) {
			return undefined;
		}
		const channel = (value: number): number =>
			Math.round(Math.min(1, Math.max(0, value)) * 255);
		return `rgb(${channel(r)}, ${channel(g)}, ${channel(b)})`;
	} catch {
		return undefined;
	}
}
