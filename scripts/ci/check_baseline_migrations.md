# Approved check-baseline migrations

`check_baseline_migrations.json` records one-time history imports, not general check exemptions.
The owner approved importing the official history already contained in commit
`608a08279f1301d7bb7a4827774de092b12e306e` while retaining strict checks for downstream changes.

- Only a push whose exact destination is `4cb7a60c17f72bc33e7b5d8b95c502ae66149e8e` uses the
  fixed official snapshot `fa0f875fe45618a224f0d054f6bc36d11fd7a989` as its comparison baseline.
- The resolver reads approval from the checked commit, never a dirty working-tree manifest.
  It verifies that the destination and official snapshot are ancestors of the approval anchor,
  and that the approval anchor is an ancestor of the checked head. Missing ancestry fails closed.
- All downstream changes since that official snapshot remain subject to normal checks, including
  the nine health findings and nine JavaScript warnings that initially blocked this migration.
- Pre-push, `scripts/check`, and CI's push-diff JavaScript warning gate share the same resolver.
  A shallow CI checkout fetches history only when a matching migration needs ancestry verification.
- Once the destination advances, subsequent pushes use the actual destination normally. This
  record cannot waive later changes or make a branch deletion/initial push skip checks.

To audit resolution without running checks:

```sh
python scripts/check_baselines.py --base <destination-commit> --head <checked-commit>
```

Do not replace this with a permanent baseline override, advisory mode, force push, or disabled hook.
