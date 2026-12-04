# Metadata Reference

What the build publishes and how to read it. The steps that produce it are in [pipeline.md](pipeline.md).

## Output Files

A release has four files, all named after the taxonomy version (`v0.6-Dec2026`, which is
also the Git tag):

| File | Content |
|------|---------|
| `BirdNET+_Taxonomy_<version>.json` | Every record with all fields |
| `BirdNET+_Taxonomy_<version>.csv` | A lighter table of the same records |
| `BirdNET+_Taxonomy_<version>_id_changes.csv` | BirdNET ID changes since the previous version; see [ID Changes](#id-changes) |
| `BirdNET+_Taxonomy_<version>.zip` | The three files above and `LICENSE-DATA.md` |

The JSON output contains full multilingual descriptions and every collected common-name locale. The CSV output is a lighter export and does not include description excerpts; scientific and common-name aliases, eBird alias codes, and metadata quality flags are exported as pipe-separated fields. It has one `common_name_<locale>` column per locale listed under `csv_export.locales` in `config.yml`, so the column set stays stable between builds. Region variants of the release locales are written with an underscore (`es_MX`, `pt_PT`, `zh_CN`); other locales in the JSON keep the code of their source, such as Wikidata's `zh-tw` or `en-gb`.

## Fields

Every record in the JSON output has these fields. A missing identifier is an empty string,
except `inat_id` and `observationorg_id`, which are integers or `null`.

| Field | Meaning |
|-------|---------|
| `birdnet_id` | `BN` and five digits; see [BirdNET IDs](#birdnet-ids) |
| `scientific_name` | Canonical binomial name; for a sound class, its English display name |
| `common_name` | English display name, or the scientific name when there is none |
| `common_name_alt` | The Clements/eBird English name of a bird, when it differs from `common_name` |
| `taxon_group` | Group such as `Aves`; sound classes use `Anthropogenic`, `Geophony`, `Human`, `Music`, or `Soundscape` |
| `class`, `order`, `family`, `genus` | The species' place in the taxonomy; see [Lineage](#lineage). Empty for sound classes |
| `record_type` | `species` or `sound_class` |
| `common_names` | Locale → common name |
| `common_name_aliases`, `scientific_name_aliases` | Search aliases; see [Aliases and Description Sources](#aliases-and-description-sources) |
| `descriptions` | Locale → description |
| `description_source` | Where the English description comes from; if there is none, the first other locale's source. Empty without a description |
| `description_sources` | Locale → source of that description |
| `translate_locales` | Locales whose description is LLM text |
| `wikipedia_urls` | Locale → Wikipedia article |
| `image`, `image_author`, `image_license`, `image_source` | The species image and its credit; see [Image Fields](#image-fields) |
| `image_crop_anchor` | `1`–`9` when a reviewed crop position overrides smart crop, otherwise `null` |
| `avicommons_image` | Reference to a bird's Avicommons photo, or `null` |
| `inat_id`, `ebird_code`, `gbif_id`, `ncbi_id`, `avibase_id`, `birdlife_id`, `ml_taxon_code`, `xc_name`, `observationorg_id`, `wikidata_qid` | External identifiers; see [Identifiers](taxonomy.md#identifiers) |
| `ebird_code_aliases` | Codes of eBird species that the record includes as aliases, because AviList lumps them; empty otherwise |
| `split_from`, `split_from_checklist` | For a reviewed split: the scientific name that covered the species before, and the checklist edition that split it; see [Split Species](taxonomy.md#split-species). Empty otherwise |
| `commonness` | See [Commonness](#commonness); `null` for sound classes |
| `metadata_quality_score`, `metadata_quality_flags` | See [Quality Filter](#quality-filter) |
| `low_resource` | See [Low-Resource Records](#low-resource-records) |
| `models` | See [Models](#models) |
| `audioset_path` | Sound classes only: the class's path in the AudioSet ontology, top class first; see [Lineage](#lineage). A list in the JSON, joined by ` > ` in the CSV |
| `audioset_id`, `parent` | Sound classes only: the AudioSet ID and the parent class, which can be empty. The CSV has `audioset_id` for every record, empty for species |

Description sources are `wikipedia`, `llm` (LLM translation or shortening of Wikipedia
text), `llm_fallback` (LLM text merged from Wikipedia articles in other languages), and
`audioset` (AudioSet's wording for a sound class). A sound class description in another
language is a translation of that wording from `overrides/sound_class_descriptions.csv`:
`llm` while it is a machine translation, `audioset` once a person reviewed it.
`utils.translate` writes its own label,
such as `Source: Wikipedia, translated by MyMemory`.

The CSV has no `common_names`, `descriptions`, `description_sources`, `translate_locales`,
`wikipedia_urls`, `image_crop_anchor`, or `parent`, and flattens the image
objects as described under [Image Fields](#image-fields).

## Aliases and Description Sources

The JSON output also includes `description_sources`, a per-locale source map,
and `scientific_name_aliases`, a list of clean binomial scientific names that
resolve to the canonical species. Non-species sound classes use
`record_type: sound_class`; their `scientific_name_aliases` and
`common_name_aliases` are both search fallbacks rather than biological names.
Reviewed manual scientific-name bridges live in `overrides/species_aliases.csv`,
and one of these outranks any source that gives the same name to another species.
Species get `common_name_aliases` from `overrides/common_name_aliases.csv`
(columns `scientific_name`, `alias`, `notes`): reviewed search terms that are
not names, such as `human vocal` for *Homo sapiens*. `overrides/label_aliases.csv`
(columns `scientific_name`, `alias`, `kind`) adds further reviewed scientific and
common-name aliases. The build fails on unknown
species, invalid or duplicate aliases, or an alias that is another species'
common name.
The build also filters source-derived aliases that collide with another
canonical species and fails if any alias conflict remains.

## Quality Filter

The build also computes `metadata_quality_score` and
`metadata_quality_flags` before BirdNET IDs are assigned. When
`metadata_quality.enabled` is true, species below `metadata_quality.min_score`
(or a stricter per-group score under `metadata_quality.group_min_scores`, e.g.
insects) or matching the configured thin-record rule are dropped and listed in the
configured report CSV, defaulting to `dev/metadata_quality_report.csv`. Groups
under `metadata_quality.keep_groups` (birds: AviList is the authority) are
scored but never dropped, so a new AviList split stays even before other
sources cover it. With `metadata_quality.keep_registered`, the same holds for any
species with a BirdNET ID in `bn_ids.json`. Species in `overrides/priority_species.csv`
are never dropped either.

`metadata_quality_flags` lists what a record lacks:

- `missing_english_description`: no English description
- `short_english_description`: an English description under 40 words
- `few_localized_descriptions`: at most one locale has 40 words or more
- `missing_image`: no real image
- `weak_external_ids`: fewer than two external identifiers
- `missing_common_name`: no common name other than the scientific name

## Low-Resource Records

Every record gets `low_resource`: `true` when it has no real image or no English
description (sound classes count the image only). It is set by the build and
clears itself once the data arrives. A record without a real image has only
`image.thumb` and `image.medium`, with no `image.src`; those URLs serve the dummy
image. The audit reports these records and does not fail on their missing text.

## Commonness

Each species gets `commonness`, a number from 0 to 100 (one decimal): the percentile of
its iNaturalist observation count within its taxon group (100 = the most
observed species of the group; species with equal counts share a value; sound
classes have none). It measures how often a species is observed and recorded
on iNaturalist, not how abundant it is in an area: conspicuous, widespread,
or easily photographed species score high, while abundant but secretive or
remote ones may score low. Comparing within taxon groups keeps groups with very
different recording effort (birds vs. insects) on the same scale. Raw
observation counts are used only inside the build (quality score, tie-breaks)
and are not published. The web UI labels it very common (80+), common (60+),
moderately common (40+), uncommon (20+), or rare (below 20).

## Lineage

Every species has `class`, `order`, `family` and `genus`. Intermediate ranks such as
suborder or subfamily are left out, because only some groups have them.

| Group | Source |
|-------|--------|
| Birds | AviList's order and family; `class` is `Aves` |
| Other animals | iNaturalist's ancestors of the species' taxon |
| Species without an iNaturalist taxon | The lineage of another species of the same genus in the taxonomy |

`genus` is the first word of `scientific_name`. `class` equals `taxon_group`, except where
iNaturalist ranks the group differently. A reviewed row in `overrides/lineage.csv`
(`scientific_name`, `class`, `order`, `family`, `source`, `notes`) wins over the sources, and
the build fails on a species without a class or family.

Sound classes have no ranks. Those with an `audioset_id` get `audioset_path`, their path in
the [AudioSet ontology](https://github.com/audioset/ontology) (CC BY-SA 4.0), for example
`["Sounds of things", "Vehicle", "Aircraft", "Helicopter"]`. Where AudioSet gives a class
several parents, the path follows the one that leads to the record's reviewed `parent`,
otherwise the first one AudioSet lists. `parent` itself stays the reviewed hierarchy among
the taxonomy's own sound classes and can differ from AudioSet's.

## Models

`models` says which models were trained on a record. It is an object keyed by model name,
empty for a record no model was trained on:

```json
"models": {"BirdNET+ V3.0": {"in_model": true, "training_hours": 428.665}}
```

| Key | Meaning |
|-----|---------|
| `in_model` | `true` when the released model has the record as a class |
| `training_hours` | Hours of training audio for the class, estimated from the training recordings |

A record with `in_model: false` had training audio, but its class was dropped from the
release: a species for having fewer than 10 training samples, a sound class because the
release keeps only 16 of them, whatever their amount of audio. The CSV has two
columns per model, named after the model's `key` in `config.yml`: `birdnet_v3.0` (`1` or
`0`) and `birdnet_v3.0_hours` (empty without training audio).

The models are listed under `models` in `config.yml`, each with a tracked class file in
`overrides/model_classes/` (`birdnet_id`, `scientific_name`, `in_model`, `training_hours`).
The build matches by `birdnet_id`; `scientific_name` is there for readers only. A row
whose ID was lumped or retired since counts for the record that replaced it, and the build
fails on an ID that names no record and has no replacement.

**BirdNET+ V3.0** ([10.5281/zenodo.24362980](https://doi.org/10.5281/zenodo.24362980)) has
11,725 classes: 11,709 species and 16 sound classes. `in_model` follows the BirdNET IDs in
the model's label file. Where the taxonomy folds several training classes into one record,
`training_hours` is that of the class the model kept, and for a record that is not in the
model it is the sum of its dropped classes.

Four sound classes of the model need care when joining by ID:

- The model was trained on the classes Boom and Rail transport, and its label file ties
  them to `BN90051` and `BN90120` under the names Explosion and Train, as in the taxonomy.
  `in_model` and the hours are on those two IDs; the taxonomy's own records Boom
  (`BN90135`) and Rail transport (`BN90137`) are newer and are not classes of the model.
- `BN90119` was Traffic in v0.5. The model was trained on Motor vehicle under this ID and
  names it so in its label file, so from v0.6 on `BN90119` is Motor vehicle. Traffic stays
  as a narrower class with the new ID `BN90139` and is not a class of the model.
- `BN90002` was Airplane in v0.5 and is Aircraft from v0.6 on, the broader class the model
  was trained on and names in its label file. Airplane stays as an alias.

## Image Fields

Images are not covered by the project's MIT License. Check each image's license before reuse; see [License](../README.md#license).

Image fields in the final metadata:

- JSON metadata stores an `image` object with `src`, `thumb`, and `medium`
- CSV metadata flattens this to a single `image_url` column containing the local served medium image URL
- The API moves `image_source`, `image_author`, and `image_license` into the `image` object (`source`, `author`, `license`)
- Birds with a matching [Avicommons](pipeline.md#step-9--avicommons) photo also carry `avicommons_image` (`null` otherwise): `src` (900 px), `thumb` (160 px), and `medium` (480 px) URLs on `static.avicommons.org`, plus `author` and `license`. It is a reference only: these URLs are not proxied or cropped, and the species `image` is unchanged
- CSV metadata flattens it to `avicommons_image_url` (the 480 px URL), `avicommons_image_author`, and `avicommons_image_license`

## BirdNET IDs

Each record receives a BirdNET ID in the format `BN{5 digits}`, stored in the git-tracked `bn_ids.json` registry. IDs fall into fixed ranges (`birdnet_ids` in `config.yml`):

| Range | Records | Example |
|-------|---------|---------|
| `BN00001`–`BN19999` | Birds | `BN00483` (Mallard) |
| `BN20000`–`BN89999` | Other animals | `BN21007` (Coyote) |
| `BN90000`–`BN99999` | Non-species sound classes | `BN90000` (Accordion) |

An ID never moves to another taxon. This holds for every ID of v0.5-Nov2026 and later,
in all three ranges, so `birdnet_id` is a stable join key from v0.5 on:

- **New records are appended.** A new record gets the next number after the highest ID
  ever used in its range. The ranges were numbered alphabetically for v0.5; later IDs
  are in order of addition.
- **A renamed record keeps its ID.** When a scientific name changes, the record with the
  new name holds the previous name in `scientific_name_aliases` and takes over its ID.
- **A lump keeps the ID of the surviving record.** The record that now holds the lumped
  name as an alias keeps its own ID; the other ID is retired.
- **A split keeps the ID with the name.** The record that keeps the scientific name keeps
  the ID, and the others get new IDs.
- **A retired ID is never used again.** It stays in the change log with the ID that
  replaces it, if there is one.
- **An ID is fixed from the build that adds it,** not only from the release. A record
  added in the version under work keeps its ID through a rename, and when it leaves again
  before the release its ID is logged as `withdrawn` and stays unused.

- **One reviewed exception.** A row in `overrides/id_takeovers.csv` (`scientific_name`,
  `takes_id_of`, `reason`) lets a record take the ID of a record that stays in the
  taxonomy. It is for an ID that a published model uses for another class than the
  taxonomy did: Motor vehicle took `BN90119` from Traffic in v0.6. The log shows the ID as
  `renamed`, and the record that gave it up as `split_from` it with a new ID.

The build fails when a record with an ID is gone and no record holds its name as an alias.
Then add the alias in `overrides/species_aliases.csv` (a rename or lump), or retire the ID
with a row in `overrides/retired_ids.csv` (`scientific_name`, `replaced_by`, `reason`;
`replaced_by` is the scientific name of a current record or empty). It also fails if a
range is full or an ID lies outside its record's range. The registry and the log are saved
only after the build has passed its audit.

### ID Changes

`bn_ids.json` maps the scientific name of every current record to its ID.
`bn_id_changes.csv`, also tracked in Git, lists every change since v0.5-Nov2026 with
the version that made it. Each release ships that version's rows as
`BirdNET+_Taxonomy_<version>_id_changes.csv`:

| Column | Meaning |
|--------|---------|
| `birdnet_id` | The ID the row is about |
| `change` | `added`, `renamed`, `retired`, `lumped_into`, `split_from`, `restored`, or `withdrawn` |
| `related_id` | `lumped_into` and `retired`: the ID that replaces it. `split_from`: the ID of the record that holds the former name |
| `old_scientific_name` | The name before the change; for `split_from`, the name that covered the species before |
| `new_scientific_name` | The name after the change; for `lumped_into` and `retired`, the name of the replacing record |

`split_from` is an added record with a reviewed former name, and `restored` is a retired
ID whose name is a record again. `withdrawn` is an ID that was added and removed again
before the version was released; `old_scientific_name` holds the name it had. The rows of a version are worked out again on every build
of that version, as the difference from the previous version, so set `taxonomy.version`
to the new version before the first build that changes a released data set.
