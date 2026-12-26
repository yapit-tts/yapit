# Licensing

**Project license:** AGPL-3.0

**Last verified:** 2026-01-02

## Verification Commands

```bash
# Frontend license summary
cd frontend && npx license-checker --summary

# Find specific license types
npx license-checker | grep -B 1 "MPL-2.0"
npx license-checker --onlyunknown

# Python dependencies (if pip-licenses available)
pip-licenses --format=csv | grep -v "MIT\|Apache\|BSD\|ISC\|LGPL\|Unlicense\|PSF\|Python"

# Check specific packages
npm info <package> license
pip show <package> | grep -i license
```

## Findings

**Frontend (548 packages):** All AGPL-compatible
- MIT (418), ISC (61), Apache-2.0 (24), BSD (24), LGPL-3 (2)
- MPL-2.0 (3): lightningcss (build tool, no modification)

**Backend:** All AGPL-compatible
- MIT, Apache-2.0, BSD, PSF/Python, Unlicense
- AGPL-3.0: PyMuPDF; LGPL-3.0: psycopg; MPL-2.0: certifi (no modification)
- GPL-2.0-or-later: pandoc, in the pypandoc_binary wheel

**Key dependencies verified:**
- kokoro-js: Apache-2.0
- misaki: Apache-2.0; its `[zh]` extra (jieba, pypinyin, pypinyin-dict, cn2an, ordered-set) is all MIT
- pypandoc_binary: MIT; the pandoc binary in its wheel is GPL-2.0-or-later, so it can be taken under GPL-3.0. The gateway runs it as a separate program
- pyopenjtalk-plus: MIT (bundles OpenJTalk + hts_engine + naist-jdic dictionary, all modified-BSD)
- Japanese G2P deps: fugashi MIT+BSD-3 (bundled MeCab under its BSD option), jaconv MIT, mojimoji Apache-2.0, unidic-lite MIT (dictionary under UniDic's BSD option)

## AGPL Compatibility Notes

Compatible licenses: MIT, BSD, Apache-2.0, ISC, LGPL, PSF, AGPL, GPL-3.0, GPL-2.0-or-later

Problematic would be: GPL-2.0-only, proprietary, CDDL

MPL-2.0: Only requires source disclosure for modifications to MPL-covered files. Using as dependency without modification is fine.
