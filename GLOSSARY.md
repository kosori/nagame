# Nagame

A self-hosted visual DAM / reference library for a designer-collector: original files stored byte-for-byte, organized by **Folders** and tags, findable by text, facet, color, and semantic search.

## Language

**Item**:
One stored original file, identified by its content hash, kept byte-for-byte as submitted. Every later submission of the same bytes is a **SourceProvenance** entry on the existing **Item**, never a second **Item**.
_Avoid_: asset, file (use **Item** for the library concept; "file" only for bytes on disk)

**Folder**:
A membership set: an **Item** can belong to many **Folders**, and **Folders** nest. Membership says nothing about who may see the **Item**.
_Avoid_: collection

**Collection**:
Reserved for the v4 permission boundary — a grouping governed by owner/editor/viewer roles. Not a synonym for **Folder**; do not use in v1-v3 screens, fields, or API names.
_Avoid_: folder

**TagAlias**:
An alternate name that resolves to exactly one canonical tag, rewritten on write so **Items** only ever carry the canonical tag.
_Avoid_: alias (unqualified)

**TagGroup**:
A named set of canonical tags (a spec'd registry grouping, `tag_groups`): membership follows TagAliases and renames transparently, so a **TagGroup** always lists canonical tags only. Groups organize the tag vocabulary; they assert nothing about any single **Item** until tags are applied.
_Avoid_: tag set, category (unqualified — say **TagGroup** or Folder)

**SourceProvenance**:
One record of where an **Item** was obtained each time its bytes were submitted — origin path or URL, author/site when known, and when. Multiple identical submissions accumulate multiple **SourceProvenance** entries on the one **Item**.
_Avoid_: alias, source (use **SourceProvenance** for the record; "source" alone only inside a **SourceProvenance** entry's fields)

**Board**:
A standalone canvas of **Spots** placed by the owner, independent of any **Folder**. An **Item** need not belong to a **Folder** to appear on a **Board**, and the same **Item** may appear in several **Spots**.
_Avoid_: moodboard

**Spot**:
One placement of an **Item** on a **Board**, with its own identity and its own normalized crop. A **Spot** is remembered when its **Item** is trashed or removed from the **Board** — restoring the **Item** returns it to its **Spot**.
_Avoid_: node, placement (unqualified)

**Title**:
The editable display name of an **Item**, seeded from its submitted filename stem at ingest. Distinct from the submitted filename itself, which never changes; both are searched.
_Avoid_: name (unqualified — say **Title** or submitted filename)

**SmartFolder**:
A persisted query whose member **Items** are computed live from the query, never hand-curated. Saving a search creates a **SmartFolder**; there is no separate saved-search entity.
_Avoid_: saved search (the UI act, not an entity)

**Smart view**:
A built-in browsing selection of **Items** defined by a property: All, Uncategorized (an **Item** in no **Folder**), Untagged (an **Item** with no tag). A **Smart view** is chosen, never saved, and is not a **SmartFolder**.
_Avoid_: saved view, filter (a filter narrows a view; it does not define one)

**Stack**:
An ordered set of **Items** presented as one, with an explicit cover **Item**. A presentation grouping only — it asserts nothing about lineage or similarity.
_Avoid_: version group, duplicate group

**Alternate**:
A near-duplicate variant kept side-by-side with its kin — a recolor, crop, or work-in-progress of the same shot — rather than deleted as a duplicate. An **Alternate** group may be presented via a **Stack**'s cover.
_Avoid_: duplicate (use for exact-hash identity), version (use for lineage)

**Version**:
A lineage relationship between two **Items** where one succeeds the other — e.g. a RAW original and its edited JPG export (`version_of`). Distinct from an **Alternate**, which claims no succession.
_Avoid_: alternate, copy

**Owner**:
The single account holder with full control of the library: imports, edits, shares, users, and hard deletes. There is exactly one **Owner**; every other human is a **Guest** or (v4) a **Collection** member.
_Avoid_: admin, user (unqualified)

**Guest**:
A visitor who reaches a **Share** without an account. A **Guest** may view what the **Share** grants and, from v2, comment under a display name on their own comments only.
_Avoid_: viewer (reserved for a v4 **Collection** role)

**Share**:
A revocable, expiring link granting a **Guest** read access. For **Items**, **Folders**, and **SmartFolders** the member set is frozen at creation — later changes never join the **Share**, though trashed **Items** drop out live. A **Board** **Share** is the exception: it points at the live **Board**.
_Avoid_: public link (a **Share** is never public by default)
