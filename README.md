# Planificateur

Petit programme qui fait une tâche par jour, à heure fixe, avec GitHub Actions.

- `planner/` : le programme (Python).
- `.github/workflows/later.yml` : les passages préparés d'avance. Chacun attend un minuteur (environnements
  `wait-AAAAMMJJ-HHMM`), puis démarre à l'heure. `account-1.yml` est l'horaire normal, gardé en dernier secours.
- Branche `state` et « Releases » : données de travail, **chiffrées** (AES-256-GCM). Elles sont illisibles sans la clé,
  qui n'est pas dans ce dépôt.
- Les journaux n'affichent que des phrases fixes, jamais de données.
- Tests : `python -m unittest`
