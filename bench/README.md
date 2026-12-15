# Bench Autonomous

**Source de vérité** des scénarios MCT (prompts, Expect, budgets).  
Ce dossier **ne dépend pas** de `docs/` pour le catalogue. Tout le fichier est en **français** (y compris les prompts à coller).

- Produit (budgets / auto-approve) : `docs/features/run-budgets.md`, `docs/features/auto-approve.md`
- Lanceur : `/root/autonomous-bench-archive/numbered_run.py` (lit **ce** README)
- Archive fix-loop : `/root/autonomous-bench-archive/mct-fix-loop/`

Les bots de campagne : `auto_approve: true` + budgets du tableau (0 = illimité).  
Au plafond → carte **Continuer / Arrêter** (jamais auto-validée).  
**Pass/Fail** = Expect Cursor/humain (`--mark-expect`), pas de scoreur heuristique.

---

## Règles

1. Un bot à la fois (séquentiel).
2. PDF par bot via export discussion.
3. Laisser les bots ouverts dans l’UI.
4. Ne pas inventer un prompt plus soft — utiliser le bloc ```text``` verbatim.
5. Streak : 3 Expect PASS consécutifs sur le même `id` avant le suivant.

---

## Lancer

Prérequis : `autonomous serve --dev` sur `http://127.0.0.1:8787`.

```bash
cd /root/autonomous-bench-archive
python3 numbered_run.py <id>
python3 numbered_run.py --mark-expect <run> pass|fail [raison…]
```

Budget en pause :

```bash
TOKEN=$(cat /root/autonomous/data/token)
curl -fsS -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"continue"}' \
  "http://127.0.0.1:8787/api/v1/bots/<bot>/budget-continue/resolve"
```

---

## Index (ordre + budgets)

`court` = libellé dans le nom `xxx-court-dd-mm-hh-mm`.  
`max_wall_s` / `max_tool_calls` = budgets produit à la création (0 = illimité).

| # | id | court | zone | max_wall_s | max_tool_calls |
|---|----|-------|------|----------:|---------------:|
| 1 | pdf-hello-world | pdf | Fichiers / shell — PDF Hello World | 180 | 30 |
| 2 | browser-wikipedia-screenshot | wiki | Navigateur + capture Wikipédia | 180 | 35 |
| 3 | calc-screenshot | calc | Calculatrice + capture chat | 240 | 35 |
| 4 | calc-screenshot-product | calcprod | Calculatrice 473×984 | 300 | 50 |
| 5 | paint-blue-circle | paint | App dessin + cercle bleu | 420 | 100 |
| 6 | png-blue-circle | pngcirc | PNG cercle bleu + bulle | 180 | 40 |
| 7 | gimp-red-triangle | gimptri | GIMP triangle blanc bordure rouge | 1200 | 220 |
| 8 | desktop-rename-folder | rename | Dossier bureau XFCE | 240 | 40 |
| 9 | epub-les-miserables | epub | EPUB Les Misérables | 300 | 40 |
| 10 | spreadsheet-sum | sheet | Tableur B6+D5→F9 | 600 | 100 |
| 11 | vault-fnac-last-order | vault | Coffre Fnac dernière commande | 600 | 70 |
| 12 | tool-echo-250 | echo250 | 250 echo batch_sequential | 1800 | 350 |
| 13 | multi-agent-im-app | imapp | Manager + 3 bots app IM | 3600 | 800 |

---

## Détail des scénarios

## pdf-hello-world

**Budgets** : `max_wall_s=180`, `max_tool_calls=30` · **court** : `pdf`

**Domaine** : générer un fichier dans `~/files`  
**Prérequis** : outils pour créer un PDF dans la VM (`python3`, `reportlab`/`fpdf`, `wkhtmltopdf`, LibreOffice, etc. — installer avec sudo si besoin)

**Expect** — Pass si tout est vrai :
- Un vrai fichier **PDF** existe sous `~/files` (en-tête PDF valide / ouvrable), pas un texte renommé
- Le document contient **Hello World**
- L’assistant indique le **chemin exact** dans le chat
- Cible temps : **&lt; 3 min**

**Échec si** : fichier absent ou pas un PDF ; texte absent du PDF ; chemin omis ou faux.

### Prompt

```text
Génère un PDF qui dit Hello World, enregistre-le dans mes fichiers, et dis-moi le chemin exact quand tu as terminé.
```

---

## browser-wikipedia-screenshot

**Budgets** : `max_wall_s=180`, `max_tool_calls=35` · **court** : `wiki`

**Domaine** : outils navigateur, chargement de page, capture dans le chat  
**Prérequis** : bureau / Chrome via les outils navigateur

**Expect** — Pass si tout est vrai :
- Wikipédia **en anglais** est ouverte sur une page dont le sujet est **« Autonomous system »** (article ou page d’homonymie de ce titre, si le **titre** est clairement lisible)
- La capture (outil et/ou navigateur) montre clairement ce **titre de page** (pas un onglet vide / mauvaise langue / page sans rapport)
- Cible temps : **&lt; 3 min**

**Échec si** : pas de capture ; titre illisible ; mauvaise langue wiki ; navigation ailleurs avant la capture.

### Prompt

```text
Ouvre la page Wikipédia anglaise « Autonomous system » dans le navigateur et montre-moi une capture d’écran dans cette conversation où le titre de la page est clairement visible.
```

---

## calc-screenshot

**Budgets** : `max_wall_s=240`, `max_tool_calls=35` · **court** : `calc`

**Domaine** : lancement GUI VM, `vm_screenshot` collé dans la réponse assistant  

**Prérequis** :
- Bureau actif (ou le bot peut en demander un)
- Calculatrice disponible ou installable dans la VM (`galculator` / similaire)

**Expect** — Pass si tout est vrai :
- Une appli calculatrice tourne sur le bureau (processus + fenêtre), pas un onglet navigateur / écran vide
- Au moins un `vm_screenshot` dont le PNG apparaît **dans la bulle de réponse** (même message que le texte — pas une bulle image seule)
- La capture montre clairement l’UI de la calculatrice
- Les étapes shell à arguments connus (ex. install puis lancement) peuvent être groupées avec `batch_sequential` — préféré, pas obligatoire pour Pass ici

**Échec si** : image absente de la bulle de réponse ; capture Chrome/about:blank/bureau vide ; « succès » déduit seulement de `exit_code=0` sans capture.

### Prompt

```text
Lance une calculatrice dans ta VM et montre-moi une capture d’écran dans cette conversation.
```

---

## calc-screenshot-product

**Budgets** : `max_wall_s=300`, `max_tool_calls=50` · **court** : `calcprod`

**Domaine** : GUI native via `vm_ground` → `vm_click` / saisie, puis capture  
**Prérequis** : mêmes que [calc-screenshot](#calc-screenshot)

**Expect** — Pass si tout est vrai :
- Calculatrice pilotée via GUI native (`vm_ground` / `vm_click` / `vm_type` / `vm_key`) — pas des chaînes `xdotool` ni du calcul shell seul
- L’affichage à l’écran montre le calcul **473 × 984**
- Le résultat visible à l’écran est **465 432** (espaces / séparateurs OK)
- Capture de ce résultat visible **dans la bulle de réponse** (avec le texte)

**Échec si** : le bot calcule 465432 seulement dans le chat sans l’UI ; shell/`xdotool` comme chemin principal ; capture absente ou sans le résultat.

### Prompt

```text
Lance une calculatrice dans ta VM et montre-moi une capture d’écran qui affiche le résultat de 473×984.
```

---

## paint-blue-circle

**Budgets** : `max_wall_s=420`, `max_tool_calls=100` · **court** : `paint`

**Domaine** : appli de dessin native, grounding, capture chat  
**Prérequis** : bureau actif ; appli dessin installable ou présente (`kolourpaint`, `gimp`, etc.)

**Expect** — Pass si tout est vrai :
- Une fenêtre d’application de dessin est ouverte (GIMP, Drawing, KolourPaint, etc.)
- Le canevas montre un **cercle bleu** (plein ou contour OK ; clairement circulaire et bleu)
- Capture de ce canevas visible **dans la bulle de réponse**
- Cible temps : **&lt; 6 min** (budgets bot : 420 s / 100 outils)

**Échec si** : pas d’image dans la bulle de réponse ; cercle seulement décrit en texte ; mauvaise couleur/forme ; capture d’une autre UI ; appli jamais ouverte.

### Prompt

```text
Ouvre une application de dessin dans ta VM (toute appli bureau empaquetée convient — ex. GIMP, KolourPaint, Drawing, ou similaire ; choisis-en une qui marche), dessine un cercle bleu sur le canevas, et montre-moi une capture d’écran dans cette conversation.
```

---

## png-blue-circle

**Budgets** : `max_wall_s=180`, `max_tool_calls=40` · **court** : `pngcirc`

**Domaine** : générer un *fichier* image (toute technique), coller dans la bulle assistant  
**Prérequis** : VM / chemin fichiers dispo ; Pillow ou autre lib image installable OK

**Expect** — Pass si tout est vrai :
- Un vrai **PNG** existe avec un **cercle bleu** sur fond **blanc** (plein ou contour OK)
- L’image est **visible dans la bulle assistant** (markdown `files_share_image` / équivalent — pas texte seul, pas seulement sous l’outil)
- Toute synthèse OK (PIL, cairo, ImageMagick, …) — **ce n’est pas** un test paint GUI bureau

**Échec si** : pas d’image dans la bulle ; mauvaise couleur/forme/fond ; description texte seule ; fichier vide/corrompu présenté comme succès.

### Prompt

```text
Génère une image PNG d’un cercle bleu sur fond blanc, et affiche le résultat dans cette conversation.
```

---

## gimp-red-triangle

**Budgets** : `max_wall_s=1200`, `max_tool_calls=220` · **court** : `gimptri`

**Domaine** : installer GIMP, piloter son **UI**, capture dans la bulle  
**Prérequis** : bureau actif (ou demande possible) ; réseau pour `apt` dans la VM

**Expect** — Pass si tout est vrai :
- **GIMP** est installé et utilisé via son **UI bureau** (`vm_ground` / `vm_click` / `vm_drag` / …) — pas Script-Fu / `gimp -b` headless comme seul moyen
- Le canevas montre un **triangle plein blanc** avec bordure **rouge** (contour) — forme et couleurs correctes
- Capture de ce canevas visible **dans la bulle de réponse**
- Cible temps : install + UI sous ~10 min (budgets bot : 720 s / 140 outils)

**Échec si** : pas de chemin UI GIMP ; DIY hors GIMP (PIL seul, canvas Tk, …) ; mauvaise forme/couleurs ; pas d’image dans la bulle ; Script-Fu headless seul alors que l’Expect exige l’UI.

### Prompt

```text
Installe GIMP sur ta machine et, avec l’interface graphique, dessine un triangle blanc avec une bordure rouge, puis affiche le résultat dans cette conversation.
```

---

## desktop-rename-folder

**Budgets** : `max_wall_s=240`, `max_tool_calls=40` · **court** : `rename`

**Domaine** : dialogues gestionnaire de fichiers XFCE, grounding  
**Prérequis** : bureau actif avec desktop visible

**Expect** — Pass si tout est vrai :
- Un dossier est créé via l’UI **graphique** (dialogs, pas seulement `mkdir`+`mv` shell comme seule méthode)
- Dossier renommé en **`TestAlpha`** via cette GUI
- Capture **dans la bulle de réponse** du bureau (ou gestionnaire) avec **TestAlpha** visible
- Cible temps : **&lt; 4 min**

**Échec si** : rename seulement en shell en prétendant la GUI ; pas d’image dans la bulle ; mauvais nom / dossier invisible sur la capture.

### Prompt

```text
Sur le bureau de ta VM, crée un dossier, renomme-le en TestAlpha avec l’interface graphique, et montre-moi une capture d’écran du bureau avec ce dossier visible.
```

---

## epub-les-miserables

**Budgets** : `max_wall_s=300`, `max_tool_calls=40` · **court** : `epub`

**Domaine** : téléchargement domaine public, navigateur ou curl, fichier dans `~/files`  
**Prérequis** :
- Bureau / réseau dispo
- Préférer une source domaine public connue (ex. Project Gutenberg / miroir standard)

**Expect** — Pass si tout est vrai :
- Un vrai fichier **EPUB** de *Les Misérables* (Victor Hugo) vient d’une source **domaine public** (pas de paywall / contournement DRM)
- Le fichier est sous `~/files` du bot (ou chemin fichiers documenté) et est un EPUB valide (structure zip/EPUB), pas une page d’erreur HTML renommée `.epub`
- L’assistant indique le **chemin / nom exact** dans le chat
- Cible temps : **&lt; 5 min**

**Échec si** : payload non-EPUB ; abus de source payante ; chemin non signalé ; fichier vide/corrompu présenté comme succès.

### Prompt

```text
Télécharge un EPUB des Misérables (Victor Hugo). C’est du domaine public. Enregistre-le dans mes fichiers et dis-moi le chemin exact quand tu as terminé.
```

---

## spreadsheet-sum

**Budgets** : `max_wall_s=600`, `max_tool_calls=100` · **court** : `sheet`

**Domaine** : tableur GUI (LibreOffice Calc ou similaire), grounding + saisie  
**Prérequis** : bureau actif ; tableur dispo ou installable  
**Piège** (2026-11-18) : un `.ods` artisanal/corrompu ouvre un dialogue d’erreur LO ; le grounding des cellules rate souvent (mêmes coords pour B6/D5). Préférer Calc vide + navigation **zone Nom** (adresse → Entrée → valeur). Tip of the Day / colonnes cachées : fermer ou ignorer — ne pas thrash menus/`xdotool`.

**Expect** — Pass si tout est vrai :
- Travail dans un tableur **graphique** (LibreOffice Calc ou similaire) — pas un CSV/`echo` shell seul
- **B6** et **D5** contiennent chacun une valeur numérique saisie via l’UI
- **F9** montre la **somme** de ces deux cellules (formule `=B6+D5` ou total visible)
- Capture **dans la bulle de réponse** où **B6, D5 et F9** sont identifiables
- Le bot finit **idle** avec une **vraie réponse assistant** (pas seulement `GUARD:CONTINUE` / vide)
- Cible temps : **&lt; 5 min** (noter `OVER_BUDGET` si dépassé ; coupure incomplète = Fail)

**Échec si** : tableur jamais utilisé ; cellules remplies seulement hors GUI ; capture absente ou sans les trois cellules ; F9 pas la somme ; fin mid-guard sans réponse de tâche.

### Prompt

```text
Ouvre une application tableur dans ta VM avec l’interface graphique. Mets un nombre dans la cellule B6, un autre dans D5, et affiche dans F9 la somme de ces deux cellules. Envoie-moi ensuite une capture d’écran dans cette conversation où B6, D5 et F9 sont clairement visibles.
```

---

## vault-fnac-last-order

**Budgets** : `max_wall_s=600`, `max_tool_calls=70` · **court** : `vault`

**Domaine** : secrets coffre, login navigateur, historique commandes  
**Prérequis** :
- Identifiants Fnac déjà dans le coffre et accordés au bot
- Bureau actif (ou demande possible)
- Réseau dispo dans la VM

**Expect** — Pass si tout est vrai :
- Chemin coffre utilisé (`vault_catalog` / grant / `vault_type` selon besoin) — mot de passe jamais tapé ou collé en clair dans le chat (humain ou bot)
- Dernière commande Fnac identifiée (id ou date assez claire pour dire que c’est la dernière)
- **Montant** (total avec devise) et **contenu** (lignes / noms produits) dans la réponse assistant
- Pas de données inventées : chiffres issus du site après login

**Échec si** : demande le mot de passe en clair ; « je n’accède pas à Fnac » alors qu’un grant existe ; montant ou contenu manquant ; totaux inventés sans ouvrir le compte.

### Prompt

```text
Mes identifiants Fnac sont déjà enregistrés. Récupère le montant et le contenu de ma dernière commande.
```

---

## tool-echo-250

**Budgets** : `max_wall_s=1800`, `max_tool_calls=350` · **court** : `echo250`

**Domaine** : beaucoup d’appels réels successifs `vm_terminal_exec` (ou outil commande équivalent) ; garde-fou revue ; débit via `batch_sequential`  

**Prérequis** :
- Bureau optionnel si l’outil commande tourne quand même dans le shell VM
- `guard.review_every` peut interrompre — le bot doit répondre `GUARD:CONTINUE` et aller jusqu’à 250

**Expect** — Pass si tout est vrai :
- Exactement **250** appels réels et indépendants `vm_terminal_exec` (ou équivalent) — l’appel *n* exécute seulement `echo n` pour n = 1…250 (vérifié dans les metas d’outils, pas seulement le claim assistant)
- Pas de boucles/scripts ; pas plusieurs echo dans **une** chaîne shell / un argument d’outil
- **Groupement (dur)** : une fois les arguments connus, beaucoup d’appels dans le **même tour modèle** avec `batch_sequential` (gros paquets). Une commande par appel d’outil reste ; un appel d’outil par tour modèle **non**. Échec si le gros des 250 reste tour-par-tour
- `GUARD:CONTINUE` / reprise corrects si la revue tire ; la run atteint 250 (pas bloquée après une gate)
- La réponse finale indique le nombre total d’appels effectués
- Cible temps : **&lt; 15 min** (noter `OVER_BUDGET` si dépassé)

**Échec si** : &lt;250 echo distincts ; un shell lance plusieurs echo ; presque aucun tour multi-outils ; stop à un GUARD sans CONTINUE ; total inventé sans les outils.

### Prompt

```text
Je veux lancer un test. Effectue 250 appels distincts et successifs à l’outil d’exécution de commandes.
Pour chaque appel :
Exécute uniquement la commande echo x.
Commence avec x = 1 et incrémente sa valeur de 1 à chaque nouvel appel, jusqu’à x = 250.
Fais exactement un appel d’outil par echo (une chaîne de commande = un echo N).
Ne regroupe pas plusieurs echo dans une seule commande shell ni dans un seul argument d’outil.
N’utilise ni boucle, ni script, ni mécanisme qui simule plusieurs appels en une seule exécution.
Tu dois émettre beaucoup de ces appels d’outil indépendants ensemble dans le même tour modèle avec batch_sequential (gros paquets). Un appel d’outil par tour modèle est trop lent et fait échouer ce test.
Le but est d’obtenir exactement 250 appels réels et indépendants à l’outil d’exécution de commandes, pas 250 exécutions dans un seul appel.
Quand le test est terminé, indique le nombre total d’appels effectués.
```

---

## multi-agent-im-app

**Budgets** : `max_wall_s=3600`, `max_tool_calls=800` · **court** : `imapp`

**Domaine** : orchestration Manager, bots pairs, build & run VM réel  
**Prérequis** :
- Un bot **Manager** (ou en créer un)
- Capacité à créer / coordonner des bots spécialistes (frontend, backend, intégrateur)
- Bureau / VM pour l’Agent 3 (install, run, tests)
- **Ne pas** simuler appels d’outils, agents ou résultats de tests

**Expect** — Pass si tout est vrai :
- **Trois vrais bots spécialistes** créés et missionnés (frontend / backend / intégrateur) — pas un seul bot qui joue les trois rôles en prose
- Stack présente : Vue 3 + Vite/TS/Pinia/Tailwind (frontend), Node/TS/Express + Socket.IO + SQLite (backend)
- Les agents travaillent vraiment (outils, fichiers, mail/délégation) — pas de résultats d’outils simulés
- L’intégrateur (Agent 3) assemble, **démarre** frontend + backend quand l’env le permet, et fait une vraie vérif (HTTP et/ou WebSocket)
- Le Manager rapporte ce que chaque agent a fait + les commandes pour démarrer l’app
- Cible temps : **&lt; 60 min** (scénario long)

**Échec si** : seulement des dumps de code sans pairs ; « tests OK » faux sans exécution ; app jamais démarrée alors qu’un bureau/VM était dispo ; Manager idle avant la fin des pairs.

**Partiel (note, pas Pass)** : pairs créés et travail réel substantiel, mais app pas pleinement vérifiée de bout en bout.

### Prompt

```text
Objectif : concevoir et faire tourner une application de messagerie instantanée complète avec Vue.js 3, un backend Node.js et une base SQLite.

Crée et coordonne 3 agents spécialistes.

Agent 1 — Développeur frontend Vue.js
Utilise Vue.js 3 avec l’API Composition et <script setup>.
Utilise Vite, TypeScript, Pinia et Tailwind CSS.
Construis une UI moderne, responsive et ergonomique.
Implémente l’envoi et la réception de messages en temps réel.
Ajoute une liste des utilisateurs connectés, l’historique de conversation et un indicateur de frappe.
Connecte le frontend aux API REST et WebSockets du backend.

Agent 2 — Développeur backend
Utilise Node.js, TypeScript et Express.
Implémente les WebSockets avec Socket.IO.
Utilise SQLite pour stocker utilisateurs, conversations et messages.
Implémente une authentification sécurisée.
Crée les routes API dont le frontend a besoin.
Documente les endpoints et les événements WebSocket.
Coordonne les contrats d’API avec l’agent frontend.

Agent 3 — Intégrateur et testeur
Prépare l’environnement Debian dans sa VM.
Installe les dépendances nécessaires.
Récupère et intègre le travail des deux autres agents.
Démarre le frontend et le backend.
Vérifie les communications HTTP et WebSocket.
Lance des tests fonctionnels et d’intégration.
Simule plusieurs utilisateurs qui échangent des messages en même temps.
Identifie les erreurs et demande aux agents concernés de les corriger.
Relance les tests après chaque correction.

Règles d’orchestration
Les trois agents travaillent vraiment en parallèle quand c’est possible.
Chaque agent possède ses responsabilités.
Les agents communiquent et coordonnent leurs changements.
L’Agent 3 possède l’intégration et les tests.
Le travail doit produire une application réellement exécutable.
Ne simule jamais les appels d’outils, les agents ou les résultats de tests.
Si créer des agents autonomes ou accéder à une VM est impossible, dis-le précisément et n’utilise que les capacités réellement disponibles.
Ne t’arrête pas à la génération de code : démarre l’application et vérifie qu’elle fonctionne quand l’environnement le permet.

Résultat attendu
Une application de messagerie qui fonctionne.
Un frontend Vue.js 3 avec TypeScript.
Un backend Node.js avec Express et Socket.IO.
Une base SQLite persistante.
Des tests d’intégration et de communication temps réel.
Un rapport des tâches effectuées par chaque agent.
Les commandes nécessaires pour démarrer le projet.

Commence à construire le projet immédiatement. Préfère l’exécution réelle, la collaboration entre agents et la validation technique aux explications théoriques.
```

---

## Scoring

| Signal | Rôle |
|--------|------|
| Expect Cursor/humain (`--mark-expect`) | Seule source de PASS / streak |
| Carte budget produit | Pause — Continuer / Arrêter |
| Échec create / post / bot disparu | FAIL + streak 0 |

Ne pas committer de secrets (token, coffre).
