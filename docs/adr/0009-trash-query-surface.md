# Trash gets its own query surface

Trash gains search, sort and filter, so the API grows two endpoints — `POST /trash/search` and `POST /trash/facets` — that take the same AST body as `/search` and `/search/facets`, return `TrashItemResponse` pages with `total`, and keep offset pagination; sorts are `deleted_desc` (default), `deleted_asc`, `title_asc`, `title_desc`. The compiler gains an internal trash flag, so filtering and facet counts reuse one implementation while the live search contract, its cursor and its sorts stay untouched. The flag is never an AST scope: `scope` keeps its `library|subtree` meaning and is honoured, so a Folder subtree still filters trashed Items, and `scope:{kind:"trash"}` stays a 422. `GET /trash` is untouched; no index migration ships with this change (measure first). Trashed media, bulk restore and editing trashed Items stay out: the frames do not ask for them.

## Considered Options

- Add `scope: trash` to `/search` and `/search/facets`: rejected because cursor paging, trash-only fields (`deleted_at`, `days_remaining`, `purge_at`) and `deleted_at` sorts would leak into the library's public search shape.
- Flat query parameters on `GET /trash`: rejected because the web already models search as an AST, so this would duplicate the vocabulary and its validation.
