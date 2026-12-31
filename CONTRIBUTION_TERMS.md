# MOVA.IO Contribution Terms v1.0

These terms apply to work that external contributors submit to Savytskyi Research.

In short: Savytskyi Research as a whole is licensed under AGPL-3.0-only and stays that way. You keep the ownership of your contribution, and you additionally license that contribution, and only that, under Apache-2.0.

## Terms

1. **License of the application.** Savytskyi Research is distributed under [AGPL-3.0-only](LICENSE). You agree that your contribution is distributed as part of it under that license.
2. **Ownership.** You keep the ownership of your work. These terms are a license, not an assignment of copyright.
3. **Additional license.** You license your original contribution under the [Apache License, Version 2.0](LICENSES/Apache-2.0.txt) to MOVA.IO d.o.o. and to all other recipients. This includes the patent license in section 3 of the Apache License.
4. **Use in other products.** Under that license, MOVA.IO d.o.o. may use your original contribution in commercial and proprietary products, private applications, hosted services, unrelated projects and client work. It must meet the conditions of the Apache License, such as keeping notices and marking changed files. Every other recipient has the same permissions for the material that this license covers.
5. **What is not covered.** The additional license covers only your own original work. It grants no rights in the surrounding AGPL application, in the work of other contributors or in existing third-party material.
6. **Your authority.** You confirm that you have the rights needed to submit your contribution on these terms. If an employer, client or anybody else has rights in it, you confirm that you have their permission.
7. **Third-party material.** You name all code, text, images, data and other assets in your contribution that are not your own original work, with their source, license and required notices. These terms do not change the license of such material.
8. **Notices.** Copyright and required attribution notices are preserved, yours included.
9. **No retroactive effect.** These terms apply only to contributions for which they were explicitly accepted. Earlier contributions stay under the terms on which they were submitted. A later version of these terms applies only to contributions accepted under that version.

## Why the Apache License is in this repository

`LICENSES/Apache-2.0.txt` is there because contributors grant it for their own contributions. **Savytskyi Research is not dual-licensed.** You may use the application as a whole only under AGPL-3.0-only, unless you have a separate agreement with the holders of the rights. Third-party components keep their own licenses, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Accept the terms

Acceptance is needed for each pull request, from everybody who wrote a part of it. That includes co-authors and reviewers whose proposed changes were applied. If a company holds the rights, a representative with the authority to license the work accepts. Bug reports, questions and ideas need no acceptance.

When the pull request is ready to merge, post this statement as a comment on it, with the full SHA of its last commit:

> I accept MOVA.IO Contribution Terms v1.0 for this pull request at commit `<SHA>`. I confirm that I have the authority to license my original contributions under Apache-2.0, including for commercial and proprietary use, and that I have disclosed applicable third-party material.

If the pull request changes afterwards, post the statement again with the new SHA. Opening a pull request, ticking a checkbox or adding a `Signed-off-by` line (DCO) is not enough, because none of these grants the additional license.

Do not post contracts or other confidential details.

## For maintainers: before a merge

1. List everybody who wrote a part. In place of `N`, use the number of the pull request. Compare the names with the accounts on its Commits tab.

   ```sh
   git fetch origin main
   git fetch origin pull/N/head
   git log --format='%h  %an%n%(trailers:key=Co-authored-by,valueonly)' origin/main..FETCH_HEAD
   ```

2. Check that each of them, or an authorized representative, posted the statement, and that its SHA is the commit you are about to merge.
3. Evaluate third-party material separately: its source, its license, its notices, and whether it can be combined with AGPL-3.0-only. Acceptance does not relicense it.
4. Save a copy of each acceptance with its link, date, account and SHA outside GitHub, because comments can be edited or deleted. Keep co-author lines when you squash.
5. If a permission is missing or unclear, do not merge.

Contributions that were submitted only under AGPL-3.0-only are not covered. Using them under other terms needs separate permission from their authors.

This process records permission. It does not guarantee that the terms are enforceable in every jurisdiction.
