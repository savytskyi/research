# Dependency license inventory

Generated from `uv.lock` and `frontend/package-lock.json` by
`python -m scripts.maintenance.dependency_licenses`. Do not edit it by hand.

The source distribution contains none of these packages. The package managers download them
from PyPI and npm. The browser build carries the notices of the modules it bundles. A container
or another binary has further obligations for native libraries. See
[binary distribution](data-distribution.md#binary-distribution) and
[third-party notices](../THIRD_PARTY_NOTICES.md).

## Python

| Package | Version | License | Use | Note |
| --- | --- | --- | --- | --- |
| aeventkit | 2.1.0 | BSD-2-Clause | transitive |  |
| annotated-types | 0.8.0 | MIT | transitive |  |
| anthropic | 2.25.0 | Apache-2.0 | direct |  |
| anyio | 4.16.0 | MIT | transitive |  |
| attrs | 26.1.0 | MIT | transitive |  |
| beautifulsoup4 | 4.15.0 | MIT | direct |  |
| certifi | 2026.10.23 | MPL-2.0 | transitive | File-level copyleft. Offer the source of the covered files with a binary. |
| cffi | 2.1.1 | MIT-0 | transitive |  |
| charset-normalizer | 3.5.2 | MIT | transitive |  |
| click | 8.5.1 | BSD-3-Clause | transitive |  |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | direct |  |
| docstring-parser | 0.18.0 | MIT | transitive |  |
| duckdb | 2.0.1 | MIT | direct |  |
| eccodes | 2.50.1 | Apache-2.0 | direct |  |
| eccodeslib | 2.50.0.34 | Apache-2.0 | transitive | Bundles OpenJPEG, libaec and libpng without their notices. The container uses Debian's ecCodes. |
| eckitlib | 2.5.0.34 | Apache-2.0 | transitive | Bundles OpenSSL 1.1, Kerberos, OpenLDAP and LGPL libraries without notices. Not in the container. |
| et-xmlfile | 2.0.0 | MIT | transitive |  |
| exchange-calendars | 4.13.4 | Apache-2.0 | direct |  |
| execnet | 2.1.2 | MIT | development |  |
| findlibs | 0.1.5 | Apache-2.0 | transitive |  |
| h11 | 0.16.0 | MIT | transitive |  |
| httpcore2 | 2.18.1 | BSD-3-Clause | transitive |  |
| httpx2 | 2.18.1 | BSD-3-Clause | direct |  |
| ib-async | 2.1.0 | BSD-2-Clause | direct |  |
| idna | 3.20 | BSD-3-Clause | transitive |  |
| iniconfig | 2.3.1 | MIT | development |  |
| jiter | 0.19.0 | MIT | transitive |  |
| jsonschema | 4.26.0 | MIT | transitive |  |
| jsonschema-specifications | 2025.9.1 | MIT | transitive |  |
| korean-lunar-calendar | 0.4.0 | MIT | transitive |  |
| mcp | 2.4.1 | MIT | direct |  |
| mcp-types | 2.4.1 | MIT | transitive |  |
| nest-asyncio | 1.6.0 | BSD-2-Clause | transitive |  |
| numpy | 2.5.4 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | direct | Wheels bundle OpenBLAS and the GCC runtime. |
| openai | 3.76.1 | Apache-2.0 | direct |  |
| openpyxl | 3.1.5 | MIT | direct |  |
| opentelemetry-api | 1.46.2 | Apache-2.0 | transitive |  |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | development |  |
| pandas | 3.1.1 | BSD-3-Clause | direct |  |
| pdfminer-six | 20260107 | MIT | transitive |  |
| pdfplumber | 0.11.10 | MIT | direct |  |
| pillow | 13.0.0 | MIT-CMU | direct |  |
| pluggy | 1.7.0 | MIT | development |  |
| pyarrow | 26.0.1 | Apache-2.0 | direct |  |
| pycparser | 3.12 | BSD-3-Clause | transitive |  |
| pydantic | 2.14.4 | MIT | direct |  |
| pydantic-core | 2.50.5 | MIT | transitive |  |
| pygments | 2.21.0 | BSD-2-Clause | development |  |
| pyjwt | 2.15.1 | MIT | transitive |  |
| pyluach | 2.3.0 | MIT | transitive | The wheel omits its license. Use config/licenses/pyluach-2.3.0.txt. |
| pypdf | 7.4.2 | BSD-3-Clause | direct |  |
| pypdfium2 | 5.15.2 | BSD-3-Clause AND Apache-2.0 | transitive | Wheels bundle PDFium with its own notices. |
| pyproj | 3.8.0 | MIT | direct |  |
| pytest | 9.2.0 | MIT | development |  |
| pytest-timeout | 2.4.0 | MIT | development |  |
| pytest-xdist | 3.9.0 | MIT | development |  |
| python-dateutil | 4.0.0 | BSD-3-Clause | transitive |  |
| python-dotenv | 1.2.4 | BSD-3-Clause | direct |  |
| python-multipart | 0.0.37 | Apache-2.0 | transitive |  |
| referencing | 0.37.0 | MIT | transitive |  |
| requests | 2.34.2 | Apache-2.0 | direct |  |
| rpds-py | 2026.9.1 | MIT | transitive |  |
| ruff | 0.17.7 | MIT | development |  |
| shapely | 2.2.0 | BSD-3-Clause | direct | Wheels bundle GEOS (LGPL-2.1). |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | transitive |  |
| soupsieve | 4.1.1 | MIT | transitive |  |
| sse-starlette | 4.0.1 | BSD-3-Clause | transitive |  |
| starlette | 1.11.2 | BSD-3-Clause | direct |  |
| toolz | 1.2.0 | BSD-3-Clause | transitive |  |
| truststore | 0.10.5 | MIT | transitive |  |
| typing-extensions | 4.16.0 | PSF-2.0 | transitive |  |
| typing-inspection | 0.4.5 | MIT | transitive |  |
| tzdata | 2025.3 | Apache-2.0 | transitive |  |
| urllib3 | 2.8.0 | MIT | transitive |  |
| uvicorn | 0.58.0 | BSD-3-Clause | direct |  |
| websocket-client | 1.9.2 | Apache-2.0 | direct |  |
| websockets | 16.1.1 | BSD-3-Clause | optional |  |
| xlrd | 2.0.2 | BSD-3-Clause AND LicenseRef-xlrd-Giffin | direct | BSD, with older portions under a BSD license that has an advertising clause. Keep both license texts and the acknowledgement in THIRD_PARTY_NOTICES.md. |

## npm runtime

| Package | Version | License | Use | Note |
| --- | --- | --- | --- | --- |
| @savytskyi/charts | 0.2.0 | MIT | direct |  |
| @types/debug | 4.1.13 | MIT | transitive |  |
| @types/estree | 1.0.9 | MIT | transitive |  |
| @types/estree-jsx | 1.0.5 | MIT | transitive |  |
| @types/hast | 3.0.5 | MIT | transitive |  |
| @types/mdast | 4.0.4 | MIT | transitive |  |
| @types/ms | 2.1.0 | MIT | transitive |  |
| @types/react | 19.2.18 | MIT | transitive |  |
| @types/unist | 3.0.3 | MIT | transitive |  |
| @ungap/structured-clone | 1.4.0 | ISC | transitive |  |
| bail | 2.0.2 | MIT | transitive |  |
| ccount | 2.0.1 | MIT | transitive |  |
| character-entities | 2.0.2 | MIT | transitive |  |
| character-entities-html4 | 2.1.0 | MIT | transitive |  |
| character-entities-legacy | 3.0.0 | MIT | transitive |  |
| character-reference-invalid | 2.0.1 | MIT | transitive |  |
| comma-separated-tokens | 2.0.3 | MIT | transitive |  |
| cookie | 1.1.1 | MIT | transitive |  |
| csstype | 3.2.3 | MIT | transitive |  |
| date-fns | 4.4.0 | MIT | direct |  |
| debug | 4.4.3 | MIT | transitive |  |
| decode-named-character-reference | 1.3.0 | MIT | transitive |  |
| dequal | 2.0.3 | MIT | transitive |  |
| devlop | 1.1.0 | MIT | transitive |  |
| estree-util-is-identifier-name | 3.0.0 | MIT | transitive |  |
| extend | 3.0.2 | MIT | transitive |  |
| hast-util-to-jsx-runtime | 2.3.7 | MIT | transitive |  |
| hast-util-whitespace | 3.0.0 | MIT | transitive |  |
| html-url-attributes | 3.0.1 | MIT | transitive |  |
| inline-style-parser | 0.2.10 | MIT | transitive |  |
| is-alphabetical | 2.0.1 | MIT | transitive |  |
| is-alphanumerical | 2.0.1 | MIT | transitive |  |
| is-decimal | 2.0.1 | MIT | transitive |  |
| is-hexadecimal | 2.0.1 | MIT | transitive |  |
| is-plain-obj | 4.1.0 | MIT | transitive |  |
| longest-streak | 3.1.0 | MIT | transitive |  |
| markdown-table | 3.1.0 | MIT | transitive |  |
| mdast-util-find-and-replace | 3.0.5 | MIT | transitive |  |
| escape-string-regexp | 5.0.0 | MIT | transitive |  |
| mdast-util-from-markdown | 2.1.0 | MIT | transitive |  |
| mdast-util-gfm | 3.1.0 | MIT | transitive |  |
| mdast-util-gfm-autolink-literal | 2.1.2 | MIT | transitive |  |
| mdast-util-gfm-footnote | 2.1.0 | MIT | transitive |  |
| mdast-util-gfm-strikethrough | 2.0.1 | MIT | transitive |  |
| mdast-util-gfm-table | 2.0.1 | MIT | transitive |  |
| mdast-util-gfm-task-list-item | 2.0.1 | MIT | transitive |  |
| mdast-util-mdx-expression | 2.0.1 | MIT | transitive |  |
| mdast-util-mdx-jsx | 3.2.2 | MIT | transitive |  |
| mdast-util-mdxjs-esm | 2.0.1 | MIT | transitive |  |
| mdast-util-phrasing | 4.1.0 | MIT | transitive |  |
| mdast-util-to-hast | 13.2.2 | MIT | transitive |  |
| mdast-util-to-markdown | 2.2.6 | MIT | transitive |  |
| mdast-util-to-string | 4.0.0 | MIT | transitive |  |
| micromark | 4.0.3 | MIT | transitive |  |
| micromark-core-commonmark | 2.0.4 | MIT | transitive |  |
| micromark-extension-gfm | 3.0.0 | MIT | transitive |  |
| micromark-extension-gfm-autolink-literal | 2.1.0 | MIT | transitive |  |
| micromark-extension-gfm-footnote | 2.1.0 | MIT | transitive |  |
| micromark-extension-gfm-strikethrough | 2.1.0 | MIT | transitive |  |
| micromark-extension-gfm-table | 2.1.2 | MIT | transitive |  |
| micromark-extension-gfm-tagfilter | 2.0.0 | MIT | transitive |  |
| micromark-extension-gfm-task-list-item | 2.1.0 | MIT | transitive |  |
| micromark-factory-destination | 2.0.1 | MIT | transitive |  |
| micromark-factory-label | 2.0.1 | MIT | transitive |  |
| micromark-factory-space | 2.1.0 | MIT | transitive |  |
| micromark-factory-title | 2.0.1 | MIT | transitive |  |
| micromark-factory-whitespace | 2.0.1 | MIT | transitive |  |
| micromark-util-character | 2.1.1 | MIT | transitive |  |
| micromark-util-chunked | 2.0.1 | MIT | transitive |  |
| micromark-util-classify-character | 2.0.1 | MIT | transitive |  |
| micromark-util-combine-extensions | 2.0.1 | MIT | transitive |  |
| micromark-util-decode-numeric-character-reference | 2.0.2 | MIT | transitive |  |
| micromark-util-decode-string | 2.0.1 | MIT | transitive |  |
| micromark-util-edit-map | 1.0.0 | MIT | transitive |  |
| micromark-util-encode | 2.0.1 | MIT | transitive |  |
| micromark-util-html-tag-name | 2.0.1 | MIT | transitive |  |
| micromark-util-normalize-identifier | 2.0.1 | MIT | transitive |  |
| micromark-util-resolve-all | 2.0.1 | MIT | transitive |  |
| micromark-util-sanitize-uri | 2.0.1 | MIT | transitive |  |
| micromark-util-subtokenize | 2.1.0 | MIT | transitive |  |
| micromark-util-symbol | 2.0.1 | MIT | transitive |  |
| micromark-util-types | 2.0.3 | MIT | transitive |  |
| ms | 2.1.3 | MIT | transitive |  |
| papaparse | 5.7.2 | MIT | direct |  |
| parse-entities | 4.0.2 | MIT | transitive |  |
| @types/unist | 2.0.11 | MIT | transitive |  |
| property-information | 7.2.0 | MIT | transitive |  |
| react | 19.2.8 | MIT | direct |  |
| react-dom | 19.2.8 | MIT | direct |  |
| react-markdown | 10.1.0 | MIT | direct |  |
| react-router | 7.18.7 | MIT | transitive |  |
| react-router-dom | 7.18.7 | MIT | direct |  |
| remark-gfm | 4.0.1 | MIT | direct |  |
| remark-parse | 11.0.0 | MIT | transitive |  |
| remark-rehype | 11.1.2 | MIT | transitive |  |
| remark-stringify | 11.0.0 | MIT | transitive |  |
| scheduler | 0.27.0 | MIT | transitive |  |
| set-cookie-parser | 2.7.3 | MIT | transitive |  |
| space-separated-tokens | 2.0.2 | MIT | transitive |  |
| stringify-entities | 4.0.5 | MIT | transitive |  |
| style-to-object | 2.0.3 | MIT | transitive |  |
| trim-lines | 3.0.1 | MIT | transitive |  |
| trough | 2.2.0 | MIT | transitive |  |
| unified | 11.0.5 | MIT | transitive |  |
| unist-util-is | 6.0.1 | MIT | transitive |  |
| unist-util-position | 5.0.0 | MIT | transitive |  |
| unist-util-stringify-position | 4.0.0 | MIT | transitive |  |
| unist-util-visit | 5.2.0 | MIT | transitive |  |
| unist-util-visit-parents | 6.1.0 | MIT | transitive |  |
| vfile | 6.0.3 | MIT | transitive |  |
| vfile-message | 4.0.4 | MIT | transitive |  |
| zwitch | 2.0.4 | MIT | transitive |  |

## npm development tools

Used to build and test. Exact versions are in the lockfile.

| License | Packages |
| --- | ---: |
| Apache-2.0 | 18 |
| BSD-2-Clause | 6 |
| BSD-3-Clause | 2 |
| BlueOak-1.0.0 | 2 |
| CC-BY-4.0 | 1 |
| ISC | 14 |
| MIT | 229 |
