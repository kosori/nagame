import { describe, expect, it } from 'vitest';
import { thumbhashAverageColor } from './thumbhash';

// Vectors produced by the reference ThumbHash encoder (thumbhash pkg
// rgbaToThumbHash) over solid-color images; expected CSS rgb() values are
// the solid colors through the decoder's average-RGBA quantization.
const RED_100x100 = '1fsDBwCIiIiHh4eHd4h4d4d4AIqHoHgI';
const TEAL_100x78 = 'WSUBBYB3h4eIiHh4h5eHj3iI/4aH';

describe('thumbhashAverageColor (#47)', () => {
	it('derives the average color from a valid hash', () => {
		expect(thumbhashAverageColor(RED_100x100)).toBe('rgb(254, 0, 1)');
		expect(thumbhashAverageColor(TEAL_100x78)).toBe('rgb(18, 128, 158)');
	});

	it('degrades to no placeholder for missing or invalid hashes', () => {
		expect(thumbhashAverageColor(null)).toBeUndefined();
		expect(thumbhashAverageColor(undefined)).toBeUndefined();
		expect(thumbhashAverageColor('')).toBeUndefined();
		expect(thumbhashAverageColor('!!!not-base64!!!')).toBeUndefined();
		expect(thumbhashAverageColor('aGVsbG8=')).toBeUndefined();
	});
});
