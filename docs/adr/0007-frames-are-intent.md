# Doop frames are intent; the API is the capability ceiling

The Doop canvas is visual intent, not a capability spec: every element in a frame must map to an endpoint the API already serves, or to the one backend change a redesign explicitly enumerates. For the three-pane redesign we allowed exactly one such change — the trash query surface (ADR 0009) — because a trash screen cannot honestly show search, sort and filter without it; everything else the frames implied (zoom chrome, trashed thumbnails, bulk restore) stays out rather than being faked.

## Considered Options

- Treat the canvas as the source of truth and build whatever it shows, adding backend later: rejected because it ships dead controls and turns design debt into API pressure.
- Trim every frame to today's API: rejected for trash, where search, sort and filter are the point of the screen; one enumerated endpoint pair is cheaper than a deliberately crippled screen.
