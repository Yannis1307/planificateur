# Planificateur

Petit programme qui fait une tâche par jour, à heure fixe, avec GitHub Actions.

- `planner/` : le programme (Python).
- Branche `state` et « Releases » : données de travail, **chiffrées** (AES-256-GCM). Elles sont illisibles sans la clé,
  qui n'est pas dans ce dépôt.
- Les journaux n'affichent que des phrases fixes, jamais de données.
- Tests : `python -m unittest`
