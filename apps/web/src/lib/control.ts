/**
 * Shared control scale (#68): one height per control family so the chrome,
 * inspector, import footer and chips stop repeating magic numbers. Plain
 * class strings, mergeable with `cn`, and mobile hit targets stay 36 px.
 */

/** Topbar control (search, Sort, Filter, Import, toggles); 36 px everywhere. */
export const topbarControlHeight = 'h-9';

/** Sidebar nav row: 36 px hit area below md, 32 px above. */
export const sidebarRowHeight = 'h-9 md:h-8';

/** Sidebar input/button: 36 px below md, 32 px above. */
export const sidebarControlHeight = 'h-9 md:h-8';

/** Folder-scope pill: 36 px mobile hit target, 24 px desktop pill. */
export const folderScopePillHeight = 'h-9 md:h-6';

/** Inspector field (text, date, select); 32 px. */
export const inspectorFieldHeight = 'h-8';

/**
 * Inspector action button; matches the default `Button` size (32 px), so
 * inspector actions use the default size without a height override.
 */
export const inspectorActionHeight = 'h-8';

/** Import dialog footer control (Save-to select, Import button); 36 px. */
export const importFooterHeight = 'h-9';

/** Facet/tag chip; 28 px pill. */
export const chipHeight = 'h-7';

/** Segmented tab item; 28 px. */
export const segmentedTabHeight = 'h-7';
