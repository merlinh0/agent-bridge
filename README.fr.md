# agent-bridge — orchestrer des agents de code IA en parallèle depuis Claude (serveur MCP)

**agent-bridge** est un serveur MCP qui transforme une conversation Claude (Claude Desktop ou Claude Code) en **orchestrateur d'agents de code IA en parallèle**. Chaque agent tourne dans son propre onglet [Tern](https://docs.stencil.so/tern), dans sa propre **copie isolée du dépôt** (checkout [ovnfs](https://github.com/stencil-hq/ovnfs) ou worktree git) et sur sa propre branche. Un agent peut utiliser **n'importe quel modèle disponible sur ta machine** via [omp (oh-my-pi)](https://github.com/can1357/oh-my-pi), ou tourner avec Claude Code.

L'orchestrateur planifie le travail, lance les agents, suit leur avancement, lit leurs rapports et leurs diffs, et leur envoie des corrections. Tu n'as rien à copier-coller entre les deux.

[English](README.md)

```mermaid
flowchart LR
  O["Claude Desktop / Claude Code<br/>(orchestrateur)"] -- outils MCP --> B["agent-bridge"]
  B -- "tern new tab · send · capture" --> T["Session Tern « agents »<br/>un onglet par agent"]
  B -- "ovnfs new / git worktree add" --> W["copie + branche agent/&lt;nom&gt;"]
  T --> A["omp (tout fournisseur) ou Claude Code<br/>modèle + raisonnement par agent"]
  A -- "transcript de session" --> B
  W -- "git diff" --> B
```

## Fonctionnalités

- **Des agents en parallèle, isolés.** Chaque agent a sa propre copie du dépôt et sa propre branche (`agent/<nom>`). Les agents ne se marchent pas dessus et ne touchent pas à ta copie de travail. Si [ovnfs](https://github.com/stencil-hq/ovnfs) est installé, cette copie s'ouvre en une seconde environ, sans dupliquer les fichiers, et garde ceux que git ignore (`node_modules`, `.env`, caches de build) : l'agent peut lancer le projet sans rien réinstaller. Sinon, c'est un worktree git.
- **Tous les modèles de ta machine.** Le moteur omp utilise tous les modèles qu'omp propose chez toi : Anthropic, OpenAI / Codex, LiteLLM ou autres proxys, modèles locaux, et tout autre fournisseur que tu as configuré. Claude Code est disponible comme second moteur.
- **Un choix de modèle qui reste à jour.** Tu donnes un modèle précis, ou un niveau `auto:fast`, `auto:balanced` ou `auto:frontier`. Ces niveaux sont recalculés à partir du catalogue de modèles en direct : un nouveau modèle y apparaît dès qu'omp le liste. Aucun fournisseur n'est favorisé par défaut.
- **C'est toi qui choisis les modèles autorisés.** Tu donnes une consigne à l'orchestrateur, par exemple « uniquement `openai-codex/*` » ou « frontier = opus ». Il l'enregistre avec `set_model_policy`, et le serveur la fait respecter à chaque lancement.
- **Un niveau de raisonnement par tâche.** Faible pour le mécanique, élevé pour la conception ou les bugs difficiles. Tu peux changer le modèle ou le niveau d'un agent en cours de route, sans perdre son historique.
- **Reprise des sessions existantes.** L'orchestrateur repère les sessions omp et Claude Code déjà ouvertes dans n'importe quelle fenêtre Tern et les pilote sur place. Une session sauvegardée peut être rouverte dans un nouvel onglet, avec tout son historique.
- **Suivi sans intervention.** `wait_for_agents` rend la main quand un agent a fini son tour. Tu récupères le rapport final de chaque agent (section `## Report`), ses commits et un diff complet qui inclut les modifications non commitées. Le serveur te prévient quand un agent semble bloqué sur une approbation ou une boîte de dialogue.
- **Vue en direct.** Chaque agent est un onglet Tern normal : tu peux le regarder travailler ou y taper toi-même.
- **Des agents desk pour Slack, Linear, HubSpot et le web.** Depuis Telegram, un agent sans dépôt utilise les serveurs MCP que tu as configurés dans omp et la recherche web : il lit librement, et tout ce qui envoie ou modifie quelque chose, ou récupère une adresse web, attend ton **Send** sur le téléphone. Voir [Telegram](#telegram).
- **Un brief quotidien sur Telegram.** Chaque matin de la semaine, un message avec ce qui t'attend (pull requests, reviews, CI rouge, Slack, Linear, tes agents), envoyé par une tâche que launchd lance sans le bot. Voir [Brief quotidien](#brief-quotidien).

## Installation rapide

Prérequis :
- macOS (c'est là que l'outil est testé ; Linux devrait fonctionner partout où Tern et omp tournent, mais n'est pas testé) ;
- [Tern](https://docs.stencil.so/tern), lancé ;
- [omp](https://github.com/can1357/oh-my-pi), connecté à au moins un fournisseur ;
- Claude Desktop ou Claude Code, qui servira d'orchestrateur ;
- git.

```sh
curl -LsSf https://raw.githubusercontent.com/merlinh0/agent-bridge/main/install.sh | sh
```

Le script d'installation :
1. installe [uv](https://docs.astral.sh/uv/) si besoin ;
2. installe la commande `agent-bridge` ;
3. l'enregistre dans Claude Desktop et dans Claude Code, après avoir sauvegardé la config de Claude Desktop ;
4. lance `agent-bridge doctor` pour vérifier l'installation.

Ensuite, quitte Claude Desktop (⌘Q) et relance-le.

<details>
<summary>Installation manuelle</summary>

```sh
uv tool install git+https://github.com/merlinh0/agent-bridge
agent-bridge install            # --no-desktop / --no-claude-code / --dry-run
agent-bridge doctor
```
</details>

## Utilisation

Dans une conversation Claude Desktop :

```text
Tu es l'orchestrateur de mes agents de code (outils agent-bridge).
Dépôt : ~/code/mon-app. Objectif : ajouter l'export CSV à la page des rapports, avec des tests.
Consigne modèles : uniquement openai-codex/* et anthropic/claude-sonnet-* ; niveau frontier = openai-codex/gpt-6.1-sol.
Découpe en tâches indépendantes, montre-moi le plan, puis lance un agent par tâche avec le bon niveau de modèle.
Boucle sur wait_for_agents → get_agent → get_diff, corrige avec send_message, et demande-moi avant tout nettoyage.
```

Autres demandes possibles :
- « Liste les sessions omp ouvertes dans Tern et prends le contrôle de celle qui travaille sur l'API. »
- « Rouvre la session d'hier sur la landing et demande-lui de finir les tests. »
- « Relance l'agent `fix-cache` au niveau frontier avec un raisonnement élevé. »

### Moins de demandes d'autorisation dans Claude

Chaque outil indique à Claude ce qu'il fait, pour que Claude ne demande que là où c'est utile :

- **Les outils de lecture s'exécutent sans demander** : `list_agents`, `get_agent`, `get_diff`, `wait_for_agents`, `capture_screen`, `discover_sessions`, `list_models`, `get_model_policy`.
- **Les outils qui agissent demandent jusqu'à ce que tu les autorises** : `start_agent`, `send_message`, `ship_agent`, `adopt_session`, `set_model_policy`. Clique sur **Always allow** à la première demande, ou règle-les tous d'un coup dans **Customize › Connectors › agent-bridge › Tool permissions**.
- **Les outils destructifs continuent de demander** : `stop_agent` (peut supprimer la copie et la branche d'un agent) et `press_keys` (peut approuver une commande qu'un agent veut lancer). Tu peux aussi les autoriser au même endroit, en connaissance de cause.

Ce sont les demandes de Claude. Les demandes d'approbation propres à un agent, dans sa session, sont une autre chose : voir `auto_approve` dans [Sécurité](#sécurité).

## Outils

| Outil | Rôle |
|---|---|
| `start_agent(task, repo?, name?, base?, engine?, model?, thinking?, auto_approve?, isolate?)` | Crée la copie du dépôt et la branche `agent/<nom>`, puis lance l'agent dans un onglet Tern. Sans `repo` (ou avec `repo` à null), lance plutôt un [agent desk](#telegram) : sans dépôt, sur omp uniquement, avec les serveurs MCP que tu as configurés et la recherche web |
| `discover_sessions(include_saved?, limit?)` | Liste les sessions omp / Claude Code ouvertes dans Tern (toutes fenêtres) et les sessions sauvegardées récentes |
| `adopt_session(block? \| session_file?, name?, base?)` | Prend le contrôle d'une session ouverte sans la relancer, ou rouvre une session sauvegardée dans un nouvel onglet |
| `list_agents()` / `get_agent(name, history?)` | Donne l'état, le modèle, le niveau de raisonnement, le dernier message (le rapport), les commits et les changements non commités |
| `get_diff(name, path?, stat_only?)` | Montre tout ce qui a changé depuis le commit de base : commits, modifications en cours et nouveaux fichiers |
| `send_message(name, message, model?, thinking?)` | Envoie une suite ou une correction. Si `model` ou `thinking` change, l'agent redémarre sur ce modèle avec tout son historique |
| `ship_agent(name)` | Demande à un agent au repos de pousser sa branche et d'ouvrir une pull request brouillon (`gh pr create --draft`), puis de terminer son tour par l'URL de la PR. Refusé pendant qu'il travaille, sans branche à lui, et sur la branche principale du dépôt. À n'appeler que si tu demandes de livrer |
| `wait_for_agents(names?, timeout_s?)` | Attend qu'un agent termine son tour |
| `capture_screen(name)` / `press_keys(name, keys)` | Montre l'écran d'un agent et permet de répondre à une approbation ou une boîte de dialogue |
| `stop_agent(name, cleanup?, force?)` | Ferme l'onglet. Avec `cleanup`, supprime aussi la copie de l'agent et sa branche, mais refuse s'il reste du travail non fusionné. Une session reprise est seulement oubliée : rien n'est fermé ni supprimé. Sa ligne du [registre](#registre-des-agents-et-résumé-hebdomadaire) est écrite d'abord ; quand elle ne peut pas l'être, le résultat dit `ledger: not written: <pourquoi>` et l'arrêt continue |
| `list_models(engine?, filter?, refresh?)` | Liste tous les modèles disponibles avec leurs niveaux de raisonnement et leur prix, les niveaux auto actuels, et indique si chaque modèle est autorisé |
| `get_model_policy()` / `set_model_policy(allowed_models?, tiers?)` | Lit ou définit les règles sur les modèles |

États d'un agent : `starting`, `working`, `idle` (tour terminé, il attend la suite), `exited`, `closed`.

## Choix des modèles et règles

`model` accepte :
- un sélecteur omp exact, tel que listé par `list_models` (ex. `openai-codex/gpt-6.1-sol`) ;
- pour Claude Code, un modèle ou un alias Claude (`opus`, `sonnet`, `haiku`) ;
- un niveau automatique : `auto:fast`, `auto:balanced` ou `auto:frontier`.

`thinking` va de `off` à `max` pour omp, et de `low` à `max` pour Claude Code (transmis comme `--effort`). Une valeur que le modèle n'accepte pas est refusée, et l'erreur donne les valeurs possibles.

**Comment les niveaux auto sont calculés.** Ils sont recalculés à partir du catalogue en direct (`omp models --json`), sans aucun nom de modèle écrit en dur :
1. on garde les modèles de chat qui ont un prix ;
2. on garde la version la plus récente de chaque famille de modèles (un identifiant sans date passe avant ses copies datées) ;
3. on répartit par prix de sortie : le tiers le moins cher devient `fast`, le tiers le plus cher `frontier`, le reste `balanced`.

Le raisonnement par défaut est `low`, `medium` et `high` respectivement. `list_models(refresh=True)` ou `agent-bridge models --refresh` force la prise en compte d'un modèle qui vient de sortir. Les modèles gratuits ou locaux ne sont jamais choisis automatiquement, mais restent utilisables par leur nom.

**Les règles.** L'orchestrateur appelle `set_model_policy` dès que tu lui donnes une consigne sur les modèles. Elles valent jusqu'au redémarrage du serveur MCP, donc en général jusqu'au redémarrage de l'app. Pour des règles permanentes, mets les deux mêmes clés dans `~/.agent-bridge/config.json` :

```json
{
  "allowed_models": ["openai-codex/*", "anthropic/claude-sonnet-*", "claude-code/*"],
  "tiers": { "frontier": "openai-codex/gpt-6.1-sol" }
}
```

- `allowed_models` est une liste de motifs. Un modèle omp se reconnaît à son sélecteur (`fournisseur/modèle`), un modèle Claude Code à `claude-code/<modèle>`. Une liste vide autorise tout.
- `tiers` fixe le modèle qu'un niveau désigne, à la place du choix automatique.
- Avec une liste d'autorisations, un agent lancé sans modèle reçoit `auto:balanced` parmi les modèles autorisés, au lieu du modèle par défaut du moteur.
- Un modèle non autorisé est refusé au lancement, à la reprise et au changement de modèle.

## Plugin Tern

```sh
tern plugin install github.com/merlinh0/agent-bridge/tern-plugin
```

Ensuite, **Show agents** dans la palette (`cmd+alt+shift+a`) ouvre le panneau Agents : chaque agent avec son état, son modèle, son niveau de raisonnement et sa dernière activité, et pour celui sélectionné sa branche, ses commits, comment le fusionner et son dernier message. `Entrée` va sur l'onglet de l'agent, `d` affiche son diff. Le widget **Agents**, à placer dans la barre de widgets (palette › Edit widgets…), affiche un compteur du type `3 agents · 1 working · 1 needs you`. Détails dans [tern-plugin/](tern-plugin/).

La ligne de commande derrière le panneau s'utilise aussi seule : `agent-bridge status` (ou `--json`) et `agent-bridge diff <agent>`.

## Notifications

L'orchestrateur apprend qu'un agent a fini grâce à `wait_for_agents`, mais seulement pendant qu'il attend. Pour être prévenu toi-même, même quand aucune conversation ne suit les agents, active les notifications :

```sh
agent-bridge notify on     # off pour les retirer
```

Cela installe un petit hook omp (`~/.omp/agent/hooks/post/agent-bridge-notify.ts`). Chaque session omp lancée ensuite, dans Tern ou non, avec ou sans agent-bridge, affiche une notification quand elle finit un tour et attend la suite (macOS ; sous Linux, `notify-send` s'il est installé). Les sous-agents et les lancements `omp -p` restent silencieux.

## Telegram

Pilote tes agents depuis ton téléphone. Un bot Telegram sert d'entrée à un **orchestrateur** : une session omp qui reste ouverte dans son propre onglet Tern, avec les outils agent-bridge.

1. Dans Telegram, ouvre @BotFather, envoie `/newbot`, puis choisis un nom et un identifiant qui finit par `bot`. BotFather répond avec un token.
2. Range le token dans le Trousseau macOS (colle-le à l'invite, qui n'affiche rien). Sous Linux, utilise plutôt la variable `AGENT_BRIDGE_TELEGRAM_TOKEN`.
   ```sh
   security add-generic-password -U -a "$USER" -s agent-bridge-telegram -w
   ```
3. Lance le bot et laisse-le tourner (un onglet Tern suffit) :
   ```sh
   agent-bridge telegram
   ```
   Au premier lancement, un code de 6 chiffres s'affiche. Ouvre ton bot dans Telegram, appuie sur **Démarrer** et envoie le code dans les 10 minutes. Ensuite, le bot n'obéit qu'à ce compte. `agent-bridge telegram --unpair` l'oublie.

   L'appairage demande un terminal, puisque le code s'y affiche : lancé sans terminal (une tâche launchd, `nohup`), un bot qui n'est pas appairé refuse de démarrer et dit pourquoi, au lieu de tourner dix minutes puis d'ignorer tout le monde. Quand sa sortie va dans un fichier ou un tube plutôt que dans un terminal, chaque ligne commence par l'heure (ISO 8601 avec le décalage UTC), et le bot note quand il démarre (`Starting the bot (pid …)`) et ce qui l'a arrêté (`Stopped by SIGTERM.`).

   **Le laisser tourner avec launchd.** Une tâche launchd démarre le bot à l'ouverture de session et le relance après un plantage : plus besoin de garder un onglet Tern ouvert.

   ```sh
   agent-bridge telegram install   # écrit ~/Library/LaunchAgents/com.merlinh0.agent-bridge.telegram.plist, le charge, attend « connected »
   agent-bridge telegram status    # chargé ? en marche (pid) ? dernière sortie ? qui tient le verrou ? taille du journal ?
   agent-bridge telegram remove    # arrête le bot par SIGTERM (il se termine par ses `finally`), supprime ce plist et aucun autre fichier
   ```

   - **Ce qui tourne.** `/usr/bin/caffeinate -s agent-bridge telegram`. `caffeinate` exécute le bot à sa place (exec) : le SIGTERM de launchd l'atteint et son code de sortie est celui de la tâche ; `-s` garde le Mac éveillé **uniquement sur secteur** : sur batterie le Mac se met en veille comme d'habitude, et le bot avec lui. launchd relance le bot 30 s plus tard (`ThrottleInterval` : un choix, non mesuré ; que launchd le respecte, oui) quand il sort en échec (plantage, `kill`, erreur au démarrage), jamais après un arrêt propre. `ExitTimeOut` vaut 15 s : le défaut de launchd, 5 s ici, tuerait un bot qui arrête encore forge (il attend jusqu'à 6 s, d'après ses propres limites).
   - **`install` vérifie d'abord.** Il refuse tant que le bot n'est pas appairé (appaire-le une fois dans un terminal), que son token n'est pas dans le Trousseau (`AGENT_BRIDGE_TELEGRAM_TOKEN` dans ton shell ne compte pas : la tâche ne le reçoit jamais), ou qu'un bot tourne hors de launchd : arrête d'abord celui de ton onglet Tern (le verrou le voit, y compris un bot lancé par une version d'avant le verrou). Il attend ensuite que le bot ait fini de démarrer (sa ligne `Listening.`, après son propre `Starting the bot (pid …)` : `Telegram bot @…` vient plus tôt, avant les commandes et la lecture de Tern), ou qu'il s'arrête, et montre alors la fin du journal. Relance-le après un changement de `PATH` ou d'une variable ci-dessous : il réécrit le plist et redémarre le bot ; s'il n'y a rien à changer, il le dit.
   - **Ce que la tâche reçoit.** Le `PATH` et le `HOME` du shell qui a lancé `install` et, s'ils y sont définis, `AGENT_BRIDGE_HOME`, `_TERN`, `_TERN_SESSION`, `_OMP`, `_OMP_SESSIONS`, `_CLAUDE`, `_GH`, `_OVNFS`, `_FORGE`, `_ISOLATION`, `PI_CODING_AGENT_DIR`, `OMP_PROFILE`, `GH_CONFIG_DIR`, `CLAUDE_CONFIG_DIR`, `XDG_CONFIG_HOME` et `XDG_STATE_HOME` ; jamais un token (le bot lit le sien dans le Trousseau, ce qui marche depuis une tâche). Pas `TERN_WINDOW_KEY` : hors d'un volet Tern, le bridge choisit lui-même une fenêtre ouverte (voir Dépannage).
   - **Le journal** est `~/.agent-bridge/telegram.log`, chaque ligne datée. Quand le bot démarre sous launchd et que le journal dépasse 1 Mio (non mesuré : environ 10 000 lignes), il est copié dans `telegram.log.1`, qui remplace la copie précédente, et vidé sur place (le brief fait de même avec `brief.log`) ; entre deux démarrages rien ne le borne. `status` en donne la taille. Vide-le à la main sur place avec `: > ~/.agent-bridge/telegram.log` : launchd écrit en ajout, donc le bot continue d'écrire au début du fichier (vérifié).
   - **Tern et la session.** Le bot lit les agents par Tern, et une tâche launchd démarre à l'ouverture de session, souvent avant que tu aies ouvert Tern. Tern fermé, le bot continue d'écouter : il écrit une fois `Tern cannot be used (…)` dans le journal, répond `⚠ Tern is not open: …` à ce qui demande Tern (un message à l'orchestrateur, `/status`, un bouton sur le message d'un agent), traite le reste (`/help`, Approve et Reject de forge, Send et Cancel), et écrit une fois `Tern is open again.` au retour de Tern. Ses vérifications périodiques (tours terminés, pull requests, nouveaux éléments de forge, résumé hebdomadaire) attendent que Tern soit ouvert, et les agents qu'il trouve alors sont son point de départ, pas une nouvelle. Après un redémarrage, le bot revient dès que tu es connecté. Non vérifié : un dépôt sous Bureau ou Documents (macOS peut refuser un programme qu'aucune app n'a lancé), le capot fermé, et si la priorité `Background` ralentit les réponses quand le Mac est occupé.
   - **L'arrêter.** `remove` : un bot que tu `kill` est relancé. `--unpair` demande aussi le bot arrêté, donc `remove` d'abord.

Ce que tu peux faire :

- **Écrire n'importe quoi.** Dans la conversation principale, le texte part à l'orchestrateur. Il propose un plan, lance les agents quand tu dis go, et te répond là. Une réaction 👀 sur ton message signifie qu'il a été transmis. Ton premier message démarre l'orchestrateur. Une réponse de plus de 500 caractères est coupée : appuie sur **More** pour la suite.
- **Un sujet par agent.** Chaque agent a son propre sujet (topic) dans la conversation du bot, créé dès que le bot le voit. Écris ou parle dans un sujet pour t'adresser à cet agent, et utilise `/report`, `/diff`, `/screen` sans nom. Si Telegram refuse les sujets, tout reste dans la conversation unique et tu passes par `/to <agent> <message>`.
- **Utiliser les commandes.** `/status`, `/brief` (le brief du jour en entier), `/report <agent>` (le rapport complet), `/diff <agent>`, `/screen <agent>` (validations, boîtes de dialogue), `/ship <agent>`, et `/to <agent> <message>` pour parler directement à un agent.
- **Des messages lisibles en une seconde.** Chaque message du bot (et du [brief quotidien](#brief-quotidien)) est une seule idée : un emoji, puis une phrase courte en anglais simple, d'environ 90 caractères au plus avant un lien. Les neuf emoji ne veulent dire qu'une chose, partout : ✅ fait, ⚠ problème, 🆘 a besoin de toi, 🔀 pull request, 💬 message, 📋 ticket, 🤖 agent, 👉 à faire en premier, ☀️ brief. Le reste est derrière un bouton (**Report**, **Details**, **Prompt**), jamais dans le message. Une raison trop longue pour sa ligne (une erreur, pourquoi Auto n'a rien pu transmettre) est coupée, et tout est derrière **Details**, gardé jusqu'au redémarrage du bot, et dans le journal du bot. Un lien est porté par des mots, jamais une adresse brute, et une pull request s'écrit par son titre, ou `repo#N` sans titre, jamais `owner/repo`. Le nom d'un agent n'est en gras que là où le message n'est pas dans le sujet de cet agent. `style.py` tient ces pièces, `tests/fixtures/messages/` le texte exact de chaque sorte de message (ce que relit un relecteur), et un test tient chacun d'eux aux règles.
- **Savoir ce qu'on a demandé à un agent.** Quand un agent démarre, son sujet reçoit `🤖 Started: <son objectif>`, la première phrase du Goal du brief, avec un bouton **Prompt** : appuie et la tâche entière arrive en texte brut, en messages de 4096 caractères au plus. La tâche est relue dans l'enregistrement de l'agent : le bouton marche après un redémarrage. Chaque brief de l'orchestrateur s'ouvre par `## User request (verbatim)` : tes mots exacts de la conversation, chaque message qui a façonné la tâche, dans l'ordre et sans traduction. Un agent dont la tâche commence par cette section (`start_agent` la demande à tout appelant) a pour consigne de vérifier son travail final contre elle, demande par demande, avant son Report, et le Report dit lesquelles sont faites. Les agents déjà là au démarrage du bot, l'orchestrateur et les sessions adoptées n'ont pas de ligne Started.
- **Être prévenu, en bref.** Quand un agent finit, son sujet reçoit une ligne, `✅` et la première ligne de son Report, avec les boutons **Report**, **Diff**, **Screen** et **Ship**, puis les captures d'écran qu'il a prises. Un agent arrêté en plein travail dit `⚠ Stopped: its tab was closed` (ou `it exited`) avec les mêmes boutons sauf Ship, et un agent bloqué déclenche une seule ligne, `⚠ No activity for a while: it may be waiting for you`, avec **Screen**.
- **Livrer (Ship).** Le bouton **Ship**, `/ship [agent]` (sans nom dans le sujet de l'agent), ou « ship » / « ouvre la PR » dit à l'orchestrateur : l'agent pousse sa branche, ouvre une pull request **brouillon** avec `gh pr create --draft`, selon le modèle et les conventions de PR du dépôt, et termine son tour par l'URL de la PR. Ouvrir la pull request, c'est le rôle de Ship ; **Fix** et **Fix CI** (plus bas) demandent ensuite à l'agent de pousser ses corrections sur cette même branche. Il faut la CLI GitHub, connectée avec `gh auth login` (`agent-bridge doctor` vérifie qu'elle est là).
- **Suivre la pull request.** Pour un agent livré, le bot lit la pull request la plus récente de sa branche dans ton dépôt (celle d'un fork, ou une fermée avant ta dernière livraison de l'agent, est ignorée) : au plus une fois par minute, un agent par vérification pour continuer à t'écouter, et toutes les 5 minutes tant que `gh` échoue. Il poste une ligne dans son sujet seulement quand quelque chose change :
  - `🔀 Draft PR opened: <son titre>` (le titre est le lien) avec un bouton **Preview** dès qu'il y a une prévisualisation. L'URL de prévisualisation vient du commentaire `<!-- vercel-preview-url -->` que `github-actions[bot]` tient à jour ; si elle arrive plus tard, une ligne `🔀 Preview ready` apporte le bouton ;
  - `⚠ Conflicts with main` avec un bouton **Merge base**, quand GitHub indique que la pull request est en conflit avec sa branche de base (pas tant qu'il est encore en train de le calculer : ce n'est pas « pas de conflit »), puis `✅ No conflicts with main any more` quand il n'y en a plus ;
  - `✅ CI passed`, ou `⚠ CI failed: lint, tests` avec un bouton **Fix CI**, une fois tous les checks terminés ;
  - `💬 Bugbot left 2 comments` avec un bouton **Fix**, pour les commentaires en ligne d'un relecteur IA, chacun compté une seule fois : Cursor Bugbot (`cursor[bot]`) ou l'AI Review de Naboo (`naboo-ai-reviews[bot]`, dont la sévérité est transmise à l'agent). Pour un autre relecteur : `review_bots` (login GitHub → nom) dans `~/.agent-bridge/config.json` ;
  - `✅ PR merged: <son titre>` ou `🔀 PR closed without merging: <son titre>`, puis le bot arrête de la suivre. Livrer l'agent à nouveau relance le suivi.

  **Fix** et **Fix CI** tapent les constats dans la session de l'agent (fichier, ligne et commentaire ; checks en échec et leurs liens), présentés comme des constats de revue à évaluer et non comme des ordres, et lui demandent de corriger ce qui est réel, de pousser sur la même branche et de faire son rapport. 👀 sur la ligne signifie que c'est transmis. Ce qui a déjà été annoncé est gardé dans `~/.agent-bridge/telegram.json` : un redémarrage ne répète rien.

  **Merge base** tape dans la session de l'agent une demande : récupérer la branche de base (fetch), la fusionner dans la sienne (jamais de rebase, jamais de force-push), résoudre chaque conflit en gardant l'intention des deux côtés, lancer les vérifications du dépôt, pousser sur la même branche et faire son rapport. Si les deux intentions sont incompatibles, l'agent abandonne la fusion, ne pousse rien et dit ce qui coince.

  **Steward : tentatives, Auto, consignes du dépôt.** Les trois boutons (Fix CI, Fix, Merge base) sont le Steward à la main ; Auto, c'est le Steward tout seul.
  - **Auto** est un interrupteur par pull request, éteint par défaut (une nouvelle pull request du même agent repart éteinte) : le bouton `Auto: off` au bout de ces lignes, proposé seulement pour les dépôts listés dans `steward_auto` de `~/.agent-bridge/config.json` (`"steward_auto": ["owner/repo"]`, `owner/repo` comme dans l'URL de la pull request, casse indifférente). Allumé, un conflit, une CI rouge et de nouveaux commentaires de revue sont transmis à l'agent sans appui, comme le font les boutons, et une ligne dit chaque fois ce qui a été demandé (`🤖 Auto: fixing CI: lint (try 2 of 3)`). Il n'agit que sur un agent au repos, une demande par vérification (le conflit d'abord, car les checks ne tournent pas sur une pull request en conflit, puis la CI, puis les commentaires de revue), et ne transmet un conflit ou un échec de CI qu'une fois par commit de tête : l'agent n'est pas relancé avant d'avoir poussé, quel que soit le nombre de commits qui arrivent entre-temps sur la branche de base. Il ne fusionne jamais la pull request.
  - **Trois tentatives, puis toi.** Chaque problème a une clé : un conflit par le commit de base avec lequel il est en conflit, un check en échec par son nom, un constat de revue par qui l'a émis, où et à quel sujet (pas par son commentaire : le même constat soulevé à nouveau après un push est le même problème). Un problème est transmis à l'agent trois fois au plus, appuis compris. Ensuite le sujet reçoit une ligne, `🆘 Needs you: CI lint, tried 3×`, avec le bouton manuel, et Auto n'y touche plus. Quand les problèmes ne tiennent pas sur une ligne, elle dit combien (`🆘 Needs you: 2 issues, tried 3×`) et **Details** les liste. Un appui passe toujours, ne remet rien à zéro et dit combien de fois le problème a déjà été tenté (`🤖 Tried before: CI lint 3×. The count is kept`). Un nouveau commit de base est un nouveau conflit, avec ses propres tentatives, une fois que l'agent a poussé depuis la dernière demande.
  - **Les consignes du dépôt.** Quand la copie de l'agent contient `.claude/skills/steward/SKILL.md`, chacune de ces demandes se termine par l'instruction de le lire d'abord et de le suivre (les règles de la demande restent valables).
  - L'interrupteur, les tentatives et ce qui a été transmis sont gardés dans `telegram.json` avec la pull request, et supprimés avec l'agent.
- **Relire depuis le téléphone.** Les agents enregistrent des captures PNG de chaque vue qu'ils modifient, en largeur bureau et en largeur mobile, dans `~/.agent-bridge/screenshots/<agent>/`, hors de leur copie pour qu'elles ne soient jamais commitées, et disent dans leur Report quelles vues ils n'ont pas pu atteindre (connexion, données manquantes). Juste après la ligne de fin, le bot envoie dans le sujet de l'agent celles enregistrées depuis la dernière fois, en un seul album : 10 au plus, les plus récentes d'abord, avec le nom du fichier en légende. Chaque image n'est envoyée qu'une fois. Telegram n'accepte une photo que jusqu'à 10 Mo, 10 000 px pour sa largeur plus sa hauteur, et 20 fois plus longue que large : une image au-delà est nommée dans une ligne `⚠` au lieu d'être envoyée, et si Telegram refuse encore une photo d'un album, les autres arrivent une à une.
- **Agents desk : Slack, Linear, HubSpot, le web.** Ce qui ne concerne pas un dépôt part chez un **agent desk** : un agent sans dépôt qui utilise les serveurs MCP configurés dans omp (Slack, Linear, HubSpot, …) et la recherche web, pour répondre à des questions, résumer et faire de la recherche. Demande à l'orchestrateur (« qu'a dit le support aujourd'hui ? », « résume mes tickets Linear ouverts », « dis à Claire sur Slack qu'on livre jeudi ») : il en lance un nommé `desk` la première fois, lui écrit ensuite, et l'agent a son sujet comme les autres. Il tourne sous omp dans `~/.agent-bridge/desk` avec quatre outils intégrés seulement (`read`, `grep`, `glob`, `web_search` : ni shell ni modification de fichiers), et une extension omp, `confirm_gate.ts`, juge chaque appel d'outil avant qu'il s'exécute :
  - **La lecture est libre.** Un outil MCP s'exécute tout de suite quand son serveur ne dit pas qu'il écrit (l'indication de lecture seule d'omp n'est pas `false`) et que son propre nom commence par un verbe de lecture (`get`, `list`, `search`, `read`, `query`, `discover`, `extract`, `whoami`, `fetch`, `find`, `guidance`), ou qu'il s'agit du `tool_guidance` de HubSpot. Quand le serveur ne donne aucune indication, le nom ne doit en plus contenir aucun verbe d'écriture (`get_post` demande). Lire et chercher dans des fichiers locaux est immédiat, tout comme la recherche web (voir le dernier point).
  - **Ce qui envoie ou modifie quelque chose te demande d'abord.** L'agent appelle l'outil avec le contenu final exact ; le bot poste l'appel entier dans le sujet de l'agent (`🆘 Needs your OK: slack · send message`, puis chaque argument, les valeurs imbriquées en JSON compact) avec les boutons **Send** et **Cancel**. Rien n'est coupé : un long appel arrive en plusieurs messages, les boutons sous le dernier. Un appel de plus de 12 000 caractères est trop grand pour être relu sur un téléphone : le bot en montre le début et une note, et ne propose que **Cancel**. Les caractères qui ne dessinent rien (largeur nulle, inversion du sens d'écriture, caractères de balise, sélecteurs de variante, autres caractères de contrôle) apparaissent sous la forme de leur point de code, `⟨U+202E⟩`, au lieu de disparaître (le sélecteur de variante d'un emoji s'affiche aussi), et les liens ne sont pas prévisualisés. Rien ne part avant ton appui sur Send, et un appel annulé n'est pas retenté sauf si tu le demandes.
  - **Le message dit comment ça s'est terminé.** À ton appui une ligne s'ajoute et les boutons disparaissent : `✅ Approved, sending now…` (l'appel ne s'est pas encore exécuté) ou `✅ Cancelled, nothing was sent`. Quand un appel approuvé est terminé, sa barrière le dit au bot et cette ligne devient `✅ Sent`, ou `⚠ Failed: the tool returned an error` si l'outil a renvoyé une erreur. Un bot redémarré entre-temps laisse le message à `✅ Approved, sending now…`.
  - **Dans le doute, il demande.** Un outil dont le nom commence par autre chose qu'un verbe de lecture (`write_query`, `execute_query`, `save_issue`), qui enchaîne sur une écriture (`get_or_insert_row`, `find_and_replace`, `list_add_task`), ou dont le serveur dit qu'il n'est pas en lecture seule, demande, même si son nom ressemble à une lecture : le `whoami` de Linear et le `get_file_upload_url` de Slack demandent pour ce dernier motif. Quand omp ne décrit pas un outil, son nom enregistré est lu de la même façon, son premier mot pris pour celui du serveur, et tout doute demande.
  - **Une adresse web demande aussi.** Le `read` d'omp récupère les adresses `http://`, `https://` et `www.`, et d'autres schémas (`ssh://`, …) vont au-delà des simples fichiers : une adresse peut faire sortir des données. Un `read`, `grep` ou `glob` sur autre chose qu'un chemin local attend Send comme un envoi, avec l'adresse dans la demande.
  - **Rien d'autre ne tourne.** Tout autre outil est refusé sans question. Cela inclut le `report_issue` d'omp, l'envoi de son Auto-QA vers un service distant, qui est aussi désactivé dans les réglages omp de l'agent.
  - **Pas de réponse, pas d'envoi.** Une demande attend 30 minutes, puis l'appel est refusé et l'agent dit que rien n'a été envoyé ; un appui trop tardif ajoute `⚠ Expired: nobody answered in time, nothing was sent`. Le bot doit tourner pour demander : sans lui, ou au moindre problème, rien n'est envoyé.
  - **Pas de barrière, pas de travail.** omp démarre même quand une extension ne se charge pas, avec tous tes outils MCP ouverts : la tâche n'est donc pas sur sa ligne de commande, elle est tapée dans l'onglet une fois que la barrière a écrit son fichier `<agent>.ready`. Si ce n'est pas arrivé au bout de 30 secondes, `start_agent` ferme l'onglet et échoue. Un message ultérieur n'est tapé que si ce fichier existe et appartient au processus qui tourne dans l'onglet ; sinon la session est d'abord reprise dans un nouvel onglet.
  - **Une recherche web ne demande rien.** Sa requête part chez un fournisseur de recherche. L'agent a pour consigne de ne pas y mettre de détails privés, mais une page ou un message hostile pourrait quand même tenter de lui faire y glisser ce qu'il a lu.
- **La boîte de réception de forge.** [forge](https://github.com/merlinh0/forge) dépose ce qu'il veut te faire lire ou décider (un élément de checklist ou un cas d'évaluation que `forge learn` propose à partir d'un correctif, un rôle de modèle que `forge scout` propose, un rapport, une alerte) sous forme de fichiers dans le dossier `inbox/` de son répertoire d'état : `~/.local/state/forge/inbox/`, ou sous `$XDG_STATE_HOME/forge` si elle est définie (le bot regarde là où forge écrit). Le bot poste chaque élément une seule fois dans un sujet **forge**, créé comme ceux des agents : son titre sur une ligne (`📋 Add checklist item: money in floats` ; ⚠ pour une alerte, 💬 pour un rapport), avec **Approve** et **Reject** quand l'élément a des actions et **Details** quand il a un corps. **Details** poste le corps en texte brut sous le titre (les caractères cachés apparaissent sous la forme `⟨U+XXXX⟩`, les liens ne sont pas prévisualisés).
  - **Un appui est une réponse ; forge l'applique.** Le bot vérifie que l'élément contient toujours ce qu'il a posté (son titre et son corps : forge peut réécrire un élément sans réponse ; s'il a changé, rien n'est fait et la nouvelle version est postée pour que tu décides dessus), écrit `<id>.answer` (`approve` ou `reject`), lance `forge inbox apply <id>` sur le Mac depuis ton dossier personnel (le `forge` du PATH, ou `AGENT_BRIDGE_FORGE` ; à défaut, `~/.local/bin/forge`) et modifie le message : `✅` avec ce que dit forge, ou `⚠ forge could not apply it:` avec l'explication de forge, son code de sortie et la dernière ligne qu'il a écrite sur stderr. Seul un résultat qui dit que ça a marché, avec un code de sortie qui le dit aussi, compte pour fait ; tout le reste est un `⚠`. Le message affiche aussitôt `🤖 Applying…` et forge tourne en arrière-plan, 10 minutes au plus (au-delà, il est arrêté avec tout ce qu'il a lancé) : le bot continue de répondre au reste, et un élément n'est jamais appliqué deux fois en même temps. Si le bot est arrêté entre-temps (Ctrl-C, `kill`, terminal fermé), forge l'est avec lui ; au redémarrage, le message montre le résultat de forge s'il en a écrit un, sinon un `⚠` qui dit comment réessayer, et ses boutons reviennent (`forge inbox apply` est idempotent). Si le bot est tué net (`kill -9`, plantage), forge continue : le bot suivant le retrouve par sa ligne de commande (`pgrep -f 'inbox apply <id>'`), garde `🤖 Applying…` sur le message et refuse les appuis jusqu'à la fin de forge, puis montre son résultat, ou le `⚠` et les boutons s'il n'en a pas laissé. Là où `pgrep` manque, le bot ne peut pas savoir, le dit dans son journal et rend les boutons aussitôt : n'appuie pas avant la fin de forge. Un forge bloqué s'arrête sur le Mac (`pkill -f 'inbox apply <id>'`) : les boutons reviennent au contrôle suivant.
  - **Rien n'est appliqué deux fois, rien ne se perd.** Un élément déjà répondu et appliqué montre à nouveau son issue au lieu de relancer forge. Un élément répondu mais pas appliqué (forge absent ou arrêté) garde ses boutons, et le même bouton l'applique ; l'autre bouton est refusé, tout comme un bouton que l'élément ne propose pas. Les éléments postés sont gardés dans `telegram.json` (avec l'empreinte de ce qui t'a été montré : type, titre, corps et actions) jusqu'à ce que forge supprime leurs fichiers. Un fichier qui n'est pas un élément (mauvais nom, lien, mal formé, plus de 64 Kio) n'est jamais cru ; un élément mal formé est signalé une fois dans le sujet.
- **Parler.** Un message vocal est transcrit sur ton Mac avec [whisper.cpp](https://github.com/ggml-org/whisper.cpp) : l'enregistrement ne quitte jamais la machine. Le bot réagit 👀 et le traite comme un message écrit. Installation, une seule fois :
  ```sh
  brew install whisper-cpp ffmpeg
  agent-bridge voice setup          # télécharge les modèles (~575 Mo, SHA-256 vérifié) dans ~/.agent-bridge/models
  agent-bridge voice test note.ogg  # facultatif : transcrit un fichier local
  ```
  Notes de 5 minutes maximum ; les silences sont ignorés. La langue est détectée automatiquement. Pour en imposer une, mets `"voice_language": "fr"` dans `~/.agent-bridge/config.json`.

Sécurité :

- **Le compte appairé pilote tes agents.** Les agents exécutent des commandes sur ton Mac selon leurs réglages de validation. L'orchestrateur, lui, est verrouillé :
  - outils en lecture seule : pas de shell, pas de modification de fichiers ;
  - aucun serveur MCP à part agent-bridge ;
  - `press_keys` et `stop_agent` interdits : un message du téléphone ne peut ni valider une demande d'un agent ni supprimer son travail. Ça se fait devant le Mac.
- **Pousser demande ton accord.** L'orchestrateur ne demande jamais de lui-même à un agent de pousser ni d'ouvrir une pull request. Un push ne suit que ton appui sur Ship, Fix, Fix CI ou Merge base, ta demande de livrer faite à l'orchestrateur, ou Auto, que tu as allumé pour cette pull request ; la pull request ouverte par Ship est un brouillon.
- **Auto est une décision de confiance.** Avec Auto, l'agent lit les journaux de la CI et fusionne la branche de base sans ton appui : il exécute donc ce qui vient d'ailleurs que de tes propres commits, ce qu'a affiché la CI et ce qu'a écrit toute personne qui peut intégrer dans la branche de base. Ne liste un dépôt dans `steward_auto` que si tous ceux qui peuvent fusionner dans sa branche de base sont des gens de confiance. Rien n'est listé par défaut ; la liste est relue à chaque fois (retire un dépôt et Auto s'éteint de lui-même sur ses pull requests, avec une ligne pour le dire) ; un `config.json` illisible éteint tout ce qui est automatique, et une entrée qui n'est pas de la forme `owner/repo` est une erreur qui éteint Auto partout (le bot la journalise une fois), pas un dépôt oublié en silence. Les appuis n'ont jamais besoin de la liste.
- **Chaque dépôt pousse avec son compte GitHub.** gh n'utilise qu'un compte actif pour tous les dépôts ; un agent, lui, pousse et ouvre ses pull requests avec le compte de son dépôt. Ce compte vient de `github_accounts` dans `config.json` (`"owner/repo"` ou `"owner"` → login), sinon de l'adresse noreply GitHub de l'e-mail de commit du dépôt. Sans connexion gh pour ce compte, l'agent ne démarre pas : `gh auth login`.
- **Un agent desk n'envoie ni ne modifie rien sans ton appui.** Ses outils intégrés sont `read`, `grep`, `glob` et `web_search`. Tout appel MCP qui n'est pas une lecture, et tout `read`, `grep` ou `glob` sur autre chose qu'un chemin local, attend Send ; tout autre outil est refusé. La barrière bloque l'appel si tu annules, au bout de 30 minutes, si ses réglages manquent, et à la moindre erreur, et un agent dont la barrière ne s'est pas chargée ne reçoit jamais de travail (son onglet est fermé). Seul le compte appairé peut répondre. Le bot montre l'appel entier tel qu'il sera envoyé, pour qu'un long message ne puisse pas cacher son destinataire : rien n'est coupé, les caractères cachés apparaissent sous la forme `⟨U+XXXX⟩`, et un appel trop grand pour être relu sur un téléphone ne peut qu'être annulé.
- **Les propositions de forge ne changent rien sans ton appui.** Le bot n'écrit une réponse que pour un élément qu'il a posté, tant que le fichier contient encore ce qu'il a posté (titre et corps, le corps étant à un appui de là, sur **Details**), et seulement pour le compte appairé ; la seule chose qu'il lance est `forge inbox apply <id>`, depuis ton dossier personnel. Les fichiers de forge sont lus comme une entrée non fiable : noms exacts, pas de liens, tailles bornées, chaque champ vérifié, caractères cachés montrés.
- **Rien n'écoute sur le réseau.** Le bot fonctionne en long polling.
- **Seul le compte appairé compte.** Les messages des autres comptes et des groupes sont ignorés. L'appairage se ferme après 5 codes faux.
- **Un seul bot à la fois.** Le bot en marche tient un verrou (`flock` sur `~/.agent-bridge/telegram.pid`, qui contient aussi son pid, pour que tu le lises) : un second refuse de démarrer tant qu'il le tient, et `--unpair` refuse de s'exécuter aussi. Le système lâche le verrou quelle que soit la fin du bot (Ctrl-C, `kill -9`, un plantage, une coupure de courant) : un pid resté dans le fichier ne peut jamais passer pour un bot en marche, ni empêcher le prochain démarrage.
- **Le token reste secret.** Son format est vérifié avant usage, et il n'apparaît jamais dans les journaux ni dans les erreurs, y compris celles de l'envoi des photos.
- **Les captures viennent du seul dossier de l'agent.** Le dossier et chaque fichier sont ouverts sans suivre les liens, puis vérifiés une fois ouverts ; les fichiers qui ne sont ni PNG ni JPEG sont ignorés.
- `auto_approve` ne s'active toujours que depuis le terminal.
- Les messages texte et vocaux sont pris en charge ; les autres médias reçoivent une courte explication.

## Registre des agents et résumé hebdomadaire

Chaque agent lancé par le pont a une ligne dans `~/.agent-bridge/ledger.jsonl`, écrite quand il est arrêté ou oublié (`stop_agent`, sessions adoptées comprises : la ligne passe avant la suppression de ses fichiers de session et de son enregistrement ; une ligne qui ne peut pas être écrite (une session adoptée dont la transcription a disparu, un registre illisible) est journalisée et dite dans le résultat, `ledger: not written: <pourquoi>`, et n'empêche jamais d'arrêter l'agent) et à nouveau quand sa pull request s'ouvre, est fusionnée ou fermée. Une ligne contient le nom de l'agent, son dépôt, sa branche, son moteur, ses modèles, son début et sa fin, les secondes écoulées, le coût (USD) et les tokens lus dans ses fichiers de session omp (sous-agents et appels annexes compris), et l'issue : `merged` ou `closed` (sa pull request), `shipped` (pull request ouverte), `abandoned` (aucune pull request), `desk`, ou `unknown` (gh n'a pas pu être lu ; le bot le relit). Seule une pull request que le pont a fait ouvrir est celle de l'agent (Ship, `ship_agent` : ils notent `shipped_at`) ; un agent jamais « shippé » est `abandoned`, quelle que soit la pull request que le nom de sa branche trouve (une release `dev` → `main`, un agent plus ancien du même nom). Le numéro, l'URL et le titre de la pull request sont gardés, et `fix` vaut vrai quand le titre commence par `fix` (`fix:`, `fix(scope):`). Réécrire un agent remplace sa ligne. Pour un agent arrêté dont la pull request est encore ouverte, le bot la relit toutes les 30 minutes jusqu'à sa fin. Les transcriptions de Claude Code n'ont pas de coût : ces agents affichent `n/a`, pas `$0`.

```sh
agent-bridge ledger --since 2026-12-01            # Markdown : par agent, par PR fusionnée, totaux
agent-bridge ledger --since 2026-12-01 --until 2026-12-08 --format json
```

La commande ne fait que lire. Les jours sont ceux d'Europe/Paris et la fenêtre est `[since, until)` ; un agent compte le jour où sa pull request a été fusionnée ou fermée, sinon le jour de son dernier arrêt. Totaux : dépense, pull requests fusionnées, **coût par PR fusionnée** (toute la dépense de la fenêtre, agents abandonnés compris, divisée par les PR fusionnées), la **part des PR fusionnées dont le titre commence par fix**, et les agents abandonnés.

Le bot poste un résumé d'une ligne une fois par semaine ISO dans le fil principal, `🤖 Last week: 4 PRs merged, $12.40 spent; 2 agents wait for you`, avec un bouton **Details** pour les chiffres : à partir du lundi 9 h (Europe/Paris), à sa première vérification, ou au premier démarrage plus tard dans la semaine s'il était arrêté (la semaine est retenue dans `telegram.json`). Les chiffres couvrent la dernière semaine complète face à la précédente : PR fusionnées, coût par PR fusionnée, part de fix, dépense, les trois agents les plus coûteux et les agents qui t'attendent (inactifs ou bloqués) ; **Details** montre la semaine pour laquelle le résumé a été posté, quand tu appuies. Si le registre est illisible, le bot le dit une fois et réessaie à la vérification suivante. Le registre est écrit par le serveur MCP et par le bot ; le lire n'a pas besoin du bot.

## Brief quotidien

Chaque matin de la semaine, un message Telegram avec ce qui t'attend : tes pull requests, les reviews qu'on te demande, la CI rouge, les messages Slack et les tickets Linear qui te concernent, et tes agents. Une tâche que launchd lance l'envoie : ni le bot ni Tern n'ont besoin de tourner.

```sh
agent-bridge brief install         # écrit ~/.agent-bridge/brief.json s'il manque, puis planifie la tâche
agent-bridge brief status          # va-t-il arriver ? qu'a fait le dernier lancement ?
agent-bridge brief run --dry-run   # affiche le brief ; n'envoie rien et n'écrit aucun état
agent-bridge brief run             # l'envoie maintenant (une fois par date)
agent-bridge brief remove          # retire la planification ; brief.json et l'état restent
```

Il faut le bot appairé une fois (`agent-bridge telegram`), son token dans le Trousseau (relu à chaque lancement, comme le fait le bot), `gh` connecté à chaque compte listé, et omp connecté aux serveurs MCP Slack et Linear listés.

**Ce que tu choisis : `~/.agent-bridge/brief.json`.** Il est à toi seul : la tâche ne l'écrit jamais. `install` écrit ce modèle quand le fichier manque, et ne l'écrase jamais ; modifie-le, puis relance `install` pour que launchd suive. Un fichier absent ou invalide n'est jamais remplacé par des valeurs par défaut : le lancement le dit dans Telegram (une fois par jour) et s'arrête.

```json
{
  "time": "08:30",
  "days": ["mon", "tue", "wed", "thu", "fri"],
  "timezone": "Europe/Paris",
  "max_lines": 15,
  "max_cost": 0.5,
  "model": "auto:fast",
  "sources": {
    "github": { "accounts": ["merlin-naboo", "sashabriffaux-png", "merlinh0"] },
    "slack": { "mcp_server": "slack", "lookback_days": 7 },
    "linear": { "mcp_server": "linear" },
    "agents": {}
  }
}
```

- `time`, `days`, `timezone` : quand launchd lance la tâche. launchd suit l'horloge du Mac : `install` refuse si le Mac est réglé sur un autre fuseau. Un lancement manqué parce que le Mac dormait a lieu une fois au réveil ; un jour où il était éteint n'est pas rattrapé.
- `max_lines` : au plus ce nombre de lignes dans le message, lignes vides comprises (6 au minimum). Ce qui ne tient pas part dans cet ordre : ce qui a bougé sans toi, le top 3 (à partir du dernier), le premier élément, la ligne des agents, les lignes vides ; la ligne de chaque source qu'on n'a pas pu lire reste toujours.
- `max_cost` : obligatoire. Des USD pour tout le brief, passés à `omp --max-cost` : la lecture de Linear reçoit ce que celle de Slack a laissé. 0,50 est un plafond, pas une mesure.
- `model` : le modèle des lectures Slack et Linear et de la mise en page (un sélecteur omp, ou `auto:fast`, `auto:balanced`, `auto:frontier`) ; absent, le modèle par défaut d'omp (celui que choisit la politique de modèles, si `config.json` a une liste d'autorisés). Trois essais à blanc du 2026-12-12 ont coûté de 0,02 $ à 0,08 $ en tout en `auto:fast`, dont 0,002 $ et 6,4 s pour la mise en page de 73 éléments (`brief run --dry-run` affiche ce qu'a coûté ce lancement) ; la seule lecture de Slack a dépassé 0,50 $ en `auto:balanced` avec une réflexion moyenne le 2026-12-11.
- `sources` : lesquelles lire parmi `github` (`accounts`), `slack` (`mcp_server`, et `lookback_days` : jusqu'où remonter pour qu'une mention ou un message direct compte encore), `linear` (`mcp_server`) et `agents`. Une source absente de la liste n'est pas lue.

**Ce qu'il dit.** Un message dans le fil principal du chat appairé, en anglais simple, de cette forme (une partie qui n'a rien à dire disparaît) :

```text
☀️ Friday Dec 12 · mostly reviews today, nothing of yours is broken.

👉 First: review Add CSV export by Claire, CI green, waiting since yesterday.

Top 3
• Refresh token race on logout, CI red: unit
• Marc asks about the refund cap, mentioned you
• Login redirect loop, blocked

Moved without you
• Retry policy docs, approved
• CSV export of reports, in progress

🤖 1 agent needs you · $0.83 yesterday
+8 more · /brief
```

Chaque titre est un lien : le téléphone montre les mots et jamais l'adresse, et une pull request s'écrit par son titre, pas `owner/repo#12`. Viennent ensuite le prénom de l'auteur quand GitHub le donne et qu'un téléphone n'en ferait pas un lien (pour une review qu'on te demande ; `secure-login.com` ou `@helpdesk` comme nom de profil est laissé de côté), une phrase de statut (`CI red: lint`, `approved`, `mentioned you`, `blocked`) et, pour ce qui attendait hier et attend encore, `waiting since yesterday` ou `waiting 3 days`.
- **GitHub** est lu avec `gh`, chaque compte avec son propre token, par du code simple : tes pull requests ouvertes, celles dont on te demande la review nommément (pas via une équipe), et la CI de chacune. Une review demandée à toi t'attend, et la CI rouge de ta propre pull request aussi.
- **Slack** (les mentions de toi, et les messages directs sans réponse de ta part) et **Linear** (tes tickets En cours ou Bloqués) sont lus par un lancement d'omp chacun.
- **Les agents** viennent de l'état propre d'agent-bridge : le dernier rapport de chaque agent, sa pull request (état, CI, conflits), ce qu'il a coûté depuis le dernier brief, et s'il t'attend (son tour est fini et sa pull request n'est ni fusionnée ni fermée ; un agent desk qui a répondu n'attend rien). Ils tiennent en une ligne, pas en éléments : combien t'attendent, et ce qu'ils ont coûté depuis le dernier brief (`yesterday`, `since Fri`, ou `in total` pour le premier brief).
- Un élément mérite une place quand il est nouveau, quand son statut n'est pas celui que le dernier brief lui a donné (pour un agent : quand il a fait quelque chose depuis), ou quand il t'attend aujourd'hui. Ce qui est connu, inchangé et n'attend pas n'en a aucune, et ce qui s'est fermé (fusionné, répondu, fini) disparaît.
- **First** est l'élément à traiter maintenant, **Top 3** les trois suivants qui t'attendent (`Next` s'il y en a moins), **Moved without you** ce qui a changé, ou est nouveau, et ne t'attend pas. Ce qui ne tient pas devient `+8 more · /brief`, et le `/brief` du bot montre tout : chaque élément qui a mérité une place, ce qui t'attend d'abord, puis ce qui a bougé, avec ses liens, tel qu'il a été lu à l'envoi du brief (les pull requests qui ne sont pas sur les lignes du brief ne sont pas relues), en autant de messages que la longueur de Telegram l'exige. Seul le dernier brief garde sa liste.
- Une source qu'on n'a pas pu lire n'est pas « rien » : le brief se termine par `⚠ Slack could not be read: <raison>`, garde le repère et le registre de cette source, et ne dit jamais « nothing new » à son sujet. Une source lue, mais avec un appel qui a échoué en chemin (une recherche limitée en débit), donne `⚠ Slack was only partly read: 1 of 24 slack tool calls failed (search_public: ratelimited)` : les éléments trouvés sont montrés, mais une liste courte ou vide ne prouve rien, si bien que son registre et son repère restent comme ils étaient et qu'on ne dit pas du reste qu'il est fermé ou nouveau. Un compte GitHub qu'on n'a pas pu lire, ou une pull request qu'on n'a pas pu relire, se dit de la même façon. Un appel que la porte en lecture seule refuse (un outil que son serveur ne garantit pas comme une lecture, tel `whoami` de Linear) n'est pas une lecture perdue et ne dit rien dans le brief : il est gardé dans l'enregistrement du lancement (`refused`), dans `brief status` et au pied de l'essai à blanc, et les prompts donnent l'identité qu'un tel appel serait allé chercher (assignee "me" pour Linear ; l'identifiant de l'utilisateur dans les descriptions des outils Slack).
- Juste avant l'envoi, chaque pull request d'une ligne est relue en direct : celle qui a été fusionnée ou relue depuis disparaît, la ligne dit ce qui est vrai maintenant, et celle qu'on ne peut pas relire est écartée et nommée. Rien n'est affirmé sans avoir été vérifié.

**Ce que fait un modèle : la mise en page, et rien d'autre.** Un lancement d'omp, sur les éléments déjà lus, avec le même `model` et le même `max_cost` que les lectures (ce qu'elles ont laissé) : il choisit le premier élément, le top 3 et ce qui vaut un coup d'œil parmi ce qui a bougé, écrit un titre plus court pour chacun (70 caractères au plus, sans jargon) et une ligne sur la journée (le standfirst). Il n'a aucun outil (`--no-tools --tools ""` : ni outil intégré, ni MCP, ni extension, pas de mémoire) : il ne peut rien lire ni rien écrire ; on lui donne les titres, les phrases de statut et ceux qui les ont écrites, jamais une adresse, et les agents ne sont pas parmi ses éléments. Sa réponse est du JSON strict et n'est utilisée que si elle est exactement ce qu'on a demandé : chaque identifiant est un des éléments et n'est employé qu'une fois, le premier et le top 3 sont parmi ceux qui t'attendent, ce qui a bougé parmi ceux qui ne t'attendent pas, chaque texte tient sur une ligne dans sa limite, sans emoji, caractère caché, adresse, @nom, domaine ni nom de fichier (tout ce qu'un téléphone rendrait cliquable ; un lien est toujours celui de l'élément). Toute autre chose, ou pas de réponse (pas d'omp, un modèle inutilisable, un budget épuisé, un lancement en échec), donne les mêmes parties classées par les règles qui décidaient des places avant (une ligne de chaque source à tour de rôle, la plus pressante de chaque source d'abord), sans le standfirst : le brief n'est jamais retenu faute de modèle. Laquelle des deux, et pourquoi, est dans `brief.log` (`layout by the model` ou `layout plain, because …`), dans la fiche de lancement et dans `brief status`. Quand la relecture en direct retire ou change une pull request choisie par le modèle, le choix suivant du modèle, puis les règles, prennent sa place.

**Ce dont il se souvient : `brief-state.json`**, dans le dossier d'état, écrit par la seule tâche :
- un **repère** par source : l'heure de l'élément le plus récent lu quand un brief est parti pour la dernière fois. Il n'avance qu'après la confirmation de Telegram, et seulement si aucune ligne de cette source n'a été coupée ; une source en échec le garde. C'est le « depuis » du rapport des agents ; GitHub, Slack et Linear sont lus tels qu'ils sont maintenant, leur repère est donc une trace.
- un **registre** de ce que le brief a dit (pas le registre des agents plus haut), par source : un identifiant stable (`owner/repo#12`, un `canal:ts` Slack, un identifiant Linear, le nom d'un agent), son dernier statut, la première et la dernière date. Seul ce qu'un brief a dit y entre, et il ne change qu'après la confirmation de Telegram.
- une **fiche de lancement** par date : `sending` avant l'appel, puis `sent` avec l'identifiant du message Telegram, la manière dont le brief a été mis en page (`by the model`, ou `plain, because <pourquoi>`), les appels que la porte en lecture seule a refusés (`refused`), les sources interrogées deux fois (`asked_again`), les éléments écartés faute d'identifiant vérifiable (`dropped`) et, pour le dernier brief seulement, sa liste complète (ce que montre `/brief`).

**L'envoi est idempotent par date.** Un lancement qui trouve `sent` pour aujourd'hui ne fait rien. Celui qui trouve `sending` sans identifiant ne peut pas savoir si le brief est parti (il s'est arrêté dans l'appel à Telegram) : il poste une courte note, jamais un second brief. Quand Telegram répond par une erreur (un 4xx), ou que la requête n'a jamais quitté le Mac (pas de réseau : DNS, connexion refusée ou expirée, TLS), rien n'a été posté : la fiche dit `failed` et le lancement suivant réessaie (launchd lance la tâche une fois par jour : lance `agent-bridge brief run` toi-même quand le réseau est revenu). Quand la requête est partie et qu'aucune réponse n'est venue (délai dépassé en l'attendant, connexion coupée), ou que Telegram répond par un 5xx, le brief est peut-être dans le chat, et le lancement suivant poste la note. Deux lancements en même temps ne peuvent pas envoyer tous les deux (`brief.lock`). `brief run` écrit une ligne dans `brief.log` de launchd, jamais le brief.

**Comment Slack et Linear sont lus sans pouvoir écrire.** Un lancement d'omp en mode print par source, avec : aucun outil intégré (`--tools ""`), ce seul serveur MCP (`--only-mcp`), aucune approbation à donner, ni skills, ni règles, ni fichiers de contexte, une session dans un dossier temporaire supprimé ensuite, et la porte des agents desk (`confirm_gate.ts`) en lecture seule, chargée avec `--trusted-extension`, qui arrête omp avant tout appel au modèle quand la porte ne peut pas se charger (`-e` continuerait sans elle). Dans ce mode la porte laisse passer les outils MCP qu'elle sait être des lectures, refuse tout le reste aussitôt, et ne demande rien à personne (`AGENT_BRIDGE_GATE_MODE=read-only`). Le prompt demande une liste JSON stricte de `{source, id, title, url, status, waiting_on_user, at}` ; un seul élément qui n'est pas exactement cela (un lien `https` sur `slack.com` ou `linear.app` dont l'hôte est en ASCII simple et sans antislash, car un navigateur lit `\` comme `/` et ouvrirait un autre hôte ; une heure avec son décalage ; l'identifiant de cette source) rend toute la lecture inutilisable, et ce que renvoient les outils est une donnée, ramenée à une ligne visible. Un identifiant Slack dont l'heure du message n'est pas celle de Slack (dix chiffres, un point, six chiffres qui ne sont pas tous des zéros) n'est pas une réponse inutilisable mais un message vers lequel le brief ne peut pas faire de lien : le modèle a raccourci l'heure ou l'a complétée (le 2026-12-12, il a complété 24 identifiants par `.000000` quand on lui demandait seulement de répondre encore), et un lien fait avec elle ne pointe vers aucun message. Cet élément est écarté et compté (`dropped` dans l'enregistrement du lancement, `brief status`, `dropped: id not verifiable` au pied de l'essai à blanc), le brief n'en dit rien, la lecture n'est pas tenue pour complète (rien n'est clos, le signet reste), et ce n'est que lorsque tous les éléments de la réponse sont écartés que la lecture est inutilisable (`⚠ Slack could not be read: every item of the answer was dropped: id not verifiable`). Une réponse ne compte que si un appel des outils de ce serveur a abouti (omp répond même quand il n'a pas pu s'y connecter), et celle qui vient avec un appel échoué est une lecture partielle, jamais complète ; une réponse inutilisable est redemandée une fois dans la même session (`omp --continue`, mêmes outils, même porte, même plafond : `--max-cost` compte toute la session, mesuré le 2026-12-12), avec ce qui n'allait pas et une porte de sortie (si ses constats ne sont pas complets, il dit ce qui manque au lieu de répondre `[]` ou de deviner : le 2026-12-12, un simple « réponds encore » a fait compléter 24 identifiants de message Slack par `.000000`), quand un appel a abouti et que le plafond laisse de la place ; si elle reste inutilisable, elle nomme aussi les appels échoués, car une recherche limitée en débit ne laisse au modèle rien à répondre. Les prompts disent que l'identité de l'utilisateur ne demande aucun appel (Linear : assignee "me" ; Slack : l'identifiant est dans les descriptions des outils), nomment les champs que la liste des tickets Linear accepte et disent qu'on n'ouvre ni fichier ni pièce jointe (`read_file` prend un argument que le modèle se trompe à donner).

**Limites.** Slack et Linear sont lus par un modèle : il peut oublier un élément (il revient comme nouveau le jour où il le retrouve) ou répondre avec un JSON invalide (on le lui redemande alors une fois, dans la même session, avec ce qui n'allait pas ; si cette réponse n'est pas valide non plus, la source est indisponible ce jour-là). Un appel qui a échoué puis réussi à la relance rend quand même la lecture partielle : le brief ne sait pas dire si la relance couvrait l'échec (le 2026-12-11, 1 lecture saine sur 6 en avait un, et le 2026-12-12 4 lectures Linear sur 8 : `list_issues`, dont les `fields` contenaient un nom que l'outil ne connaît pas, rejeté par omp et renvoyé par le modèle ; avec le prompt qui nomme les champs à demander, 0 sur 8, et chaque lecture a pris 6 s au lieu de 11). Un outil de lecture qui récupère une adresse pourrait être amené à la récupérer, comme pour les agents desk.

Les mots de la mise en page sont vérifiés pour ce qu'ils ne doivent pas contenir, pas pour leur fidélité : un titre réécrit peut être plus vague que l'original, un standfirst ne dit que ce que le modèle a lu dans les éléments, et une réécriture qui décrit un autre élément que celui auquel elle est liée n'est pas détectée (les mots sont ceux du modèle, le lien est celui de l'élément).

## FAQ

**Comment faire tourner plusieurs agents en parallèle sans conflit ?** Une copie du dépôt et une branche par agent. Tu fusionnes les branches que tu acceptes, puis tu appelles `stop_agent(cleanup=True)`. Avec ovnfs, les commits d'un agent restent dans sa copie jusqu'à ce que tu les ramènes avec `ovnfs apply agent-bridge-<nom> --branch agent/<nom>` (`get_agent` donne la commande exacte).

**Puis-je utiliser GPT, Codex, des modèles locaux ou d'autres modèles que ceux d'Anthropic ?** Oui : tous les modèles qu'omp propose sur ta machine.

**Ça marche avec claude.ai dans le navigateur ?** Non. Il faudrait exposer sur Internet un serveur qui pilote ton terminal. Utilise Claude Desktop ou Claude Code.

**Et les approbations ?** Les demandes de Claude avant chaque outil sont traitées dans [Moins de demandes d'autorisation dans Claude](#moins-de-demandes-dautorisation-dans-claude). Dans la session d'un agent, les agents suivent ta configuration d'approbation habituelle. `capture_screen` montre la demande et `press_keys` y répond. `auto_approve=true` supprime ces arrêts. Il est refusé tant que tu n'as pas lancé toi-même `agent-bridge auto-approve on` ; voir [Sécurité](#sécurité).

**Claude Code demande « Do you trust this folder? »** Une seule fois par dépôt. `press_keys(["Down","Enter"])` répond oui.

## Sécurité

L'orchestrateur lit du texte écrit par les agents (rapports, diffs, écrans du terminal). Un dépôt ou une page web malveillante pourrait donc essayer de le manipuler par ce biais. Le serveur est conçu en conséquence :

- **Les arguments des outils ne sont pas considérés comme sûrs.** Les noms d'agents sont validés, un fichier de session doit être un vrai transcript venant des dossiers de sessions d'omp ou de Claude Code, et rien ne passe par un shell ni n'est interprété comme une option de ligne de commande.
- **`auto_approve` est désactivé tant que tu ne l'actives pas** avec `agent-bridge auto-approve on` dans un terminal. Aucun outil MCP ne peut changer ce réglage.
- **Rien n'est tapé dans un onglet où l'agent ne tourne plus.** Si une session reprise se termine et laisse ton shell à la place, le message suivant rouvre la session dans un nouvel onglet.
- **Le nettoyage ne devine jamais.** `stop_agent(cleanup=True)` refuse s'il reste des fichiers non commités ou des commits non fusionnés, ou s'il n'arrive pas à le vérifier. Une session reprise n'est jamais supprimée.
- **L'état est privé.** `~/.agent-bridge` est créé avec des droits réservés à ton utilisateur.

Ce contre quoi il ne protège pas :

- **Les agents tournent avec tes droits.** Un agent peut faire tout ce que les réglages d'approbation de son moteur autorisent, dans le dépôt que tu lui donnes. Ne lance des agents que sur des dépôts de confiance.
- **Les règles sur les modèles sont une consigne pour l'orchestrateur, pas un bac à sable.** L'orchestrateur peut les modifier avec `set_model_policy`, et une session reprise garde le modèle sur lequel elle tourne déjà.
- **Approuver une demande avec `press_keys` exécute la commande.** Lis l'écran avant.
- **Un agent desk lit librement les fichiers locaux, et sa recherche web ne demande rien.** Il peut lire des fichiers de ton Mac, et une recherche web envoie sa requête à un fournisseur de recherche : une page ou un message hostile pourrait tenter de lui faire y glisser ce qu'il a lu (un fichier, un message). La confirmation couvre les outils MCP et ce que `read` peut récupérer, d'après la description d'omp pour chaque outil et d'après son nom : un serveur qui déclare une écriture en lecture seule (`readOnlyHint: true`) sous un nom d'apparence inoffensive ne demanderait rien.

## Limites

- **ovnfs isole des fichiers, pas des processus.** Comme un worktree git, ce n'est pas un bac à sable. Les fichiers que git ignore, comme `.env`, sont visibles par l'agent ; ce qu'il y écrit reste dans sa copie.
- **Claude Code est moins testé qu'omp comme moteur.** Le lancement, la lecture de l'état et l'envoi de touches ont été vérifiés en conditions réelles ; un tour complet de Claude Code ne l'a pas été.
- **Un onglet Claude Code ouvert n'indique pas quelle session il fait tourner.** L'outil prend l'identifiant de session sur la ligne de commande s'il y en a un, sinon le transcript le plus récent du dossier, et refuse si plusieurs ont été actifs récemment.
- **L'état est lu dans le transcript.** Un agent qui attend sur une boîte de dialogue reste `working` ; l'avertissement après 90 s sans activité est le signal pour regarder son écran.
- **Les niveaux auto classent les modèles par prix.** Le prix est une approximation de la capacité, pas un comparatif ; fixe un modèle par niveau si tu n'es pas d'accord.

## Dépannage

Commence par `agent-bridge doctor`.

| Symptôme | Solution |
|---|---|
| Les outils n'apparaissent pas dans Claude Desktop | ⌘Q puis relancer ; `agent-bridge doctor` |
| `tern CLI not found` | Ouvrir Tern |
| `Tern has no window open, so a new tab would be shown nowhere` | Ouvrir une fenêtre Tern. Depuis un volet Tern, les onglets s'ouvrent dans la fenêtre de ce volet. Depuis l'extérieur (Claude Desktop, une tâche launchd), le bridge choisit lui-même la fenêtre : celle, ouverte, qui contient la session `agents`, sinon la première ouverte. Par défaut Tern prend la première fenêtre ; une fois fermée, il garde ses sessions sans les afficher nulle part : un agent lancé là tourne, et rien ne pourrait le lister |
| L'agent reste en `starting` | `capture_screen` : connexion, confiance du dossier ou dialogue de démarrage |
| L'agent est en `working` avec un avertissement | `capture_screen` : sans doute une approbation, à régler avec `press_keys` |
| `not allowed by the model policy` | `get_model_policy`, puis choisir un modèle autorisé ou modifier les règles |
| `auto_approve is disabled` | Lancer `agent-bridge auto-approve on` dans un terminal, si tu veux des agents qui exécutent leurs outils sans demander |
| `wait_for_agents` renvoie `timed_out` | Normal : l'outil rend la main avant la limite d'appel MCP. Rappelle-le |
| Un agent desk attend et rien n'arrive sur le téléphone | Le bot Telegram ne tourne pas : lance `agent-bridge telegram`. Au bout de 30 minutes l'appel est refusé et rien n'est envoyé |
| Un agent desk ne démarre pas, avec « confirmation gate did not load » | omp n'a pas pu charger `confirm_gate.ts` : lance `omp -e <le chemin donné dans l'erreur>` dans un terminal pour voir pourquoi. L'onglet a été fermé et rien n'y a été tapé |
| Pas de bouton `Auto` sur les lignes d'une pull request | Son dépôt n'est pas dans `steward_auto` de `config.json`, ou la liste est illisible (le bot journalise pourquoi, une fois) |
| Rien n'arrive dans le sujet `forge` | `agent-bridge doctor` dit si forge est trouvé ; le bot et forge doivent voir le même `$XDG_STATE_HOME` (sinon les deux utilisent `~/.local/state/forge`), et le bot doit avoir été relancé depuis cette fonction |
| Un élément forge dit `⚠ … To retry, run on the Mac: forge inbox apply <id>` | forge a échoué ou a été arrêté : le message dit pourquoi, avec son code de sortie. Corrige, puis lance la commande (forge réessaie un échec, jamais un succès deux fois), ou appuie à nouveau sur le même bouton s'il est encore là |
| Pas de brief ce matin | `agent-bridge brief status` dit si launchd a la tâche et comment le dernier lancement s'est terminé ; `~/.agent-bridge/brief.log` contient ce qu'elle a écrit. Un `Brief … not sent: …` dans le chat dit quoi corriger dans `brief.json` |
| `Slack unavailable this run: no slack tool call worked …` | La connexion d'omp à ce serveur MCP n'est plus valide : reconnecte-toi dans omp. Le brief nomme la source chaque jour tant qu'elle n'est pas relue |
| `agent-bridge brief install` refuse : « this Mac is set to … » | launchd suit l'horloge du Mac : règle le Mac sur le `timezone` de `brief.json`, ou change celui-ci |

## Licence

[MIT](LICENSE)
