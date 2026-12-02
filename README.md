<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.png">
    <img src="docs/brand/logo.png" alt="Photon iMessage" width="420">
  </picture>
</p>

# Photon iMessage pour Home Assistant

Intégration Home Assistant (custom component, installable avec HACS) pour **envoyer des iMessages** via [Photon](https://photon.codes), avec ta clé API.

Elle marche avec **les deux versions de Photon** :

| | Photon **Beta 2.0** | Photon **Stable** (Spectrum) |
|---|---|---|
| Tableau de bord | app.beta.photon.codes | app.photon.codes |
| Identifiants | ID projet `pho_prj_…` + clé API projet `pho_sk_…` | ID projet + secret projet |
| API utilisée | REST `https://api.photon.codes/v1` (`Photon-Version: 2026-07-01`) | `spectrum.photon.codes` (jetons de ligne) puis gRPC `photon.imessage.v1` |
| Lignes | ligne partagée (assignment) ou ligne dédiée | mode partagé ou ligne dédiée |

Uniquement l'envoi d'iMessages (texte). Pas de réception, pas de SMS/WhatsApp/etc.

## Aperçu

| Choix de la version | Clé API |
|---|---|
| ![Choix de la version de Photon](docs/screenshots/01-choix-version.png) | ![Formulaire Photon Beta 2.0](docs/screenshots/02-identifiants-beta.png) |
| **Destinataires par défaut** | **Appareil et entités notify** |
| ![Options : destinataires](docs/screenshots/04-destinataires.png) | ![Appareil avec ses notificateurs](docs/screenshots/05-appareil.png) |
| **Action « Envoyer un iMessage »** | **Réponse de l'action** |
| ![Action dans les outils de développement](docs/screenshots/06-action.png) | ![Réponse avec l'identifiant du message](docs/screenshots/07-action-reponse.png) |

<sub>Captures faites sur Home Assistant 2026.11.3, avec des identifiants et des numéros fictifs.</sub>

## Installation

### HACS (recommandé)
1. HACS → menu ⋮ → *Custom repositories* → ajoute l'URL de ce dépôt, catégorie **Integration**.
2. Installe **Photon iMessage**, puis redémarre Home Assistant.

### Manuelle
Copie `custom_components/photon_imessage` dans le dossier `config/custom_components/` de Home Assistant et redémarre.

## Configuration

*Paramètres → Appareils et services → Ajouter une intégration → Photon iMessage*, puis choisis la version :

- **Beta 2.0** : ID du projet (`pho_prj_…`, dans *Settings* du projet) + clé API (`pho_sk_…`, page *API keys*). La clé doit avoir `project:read`, `project:write` et `platforms:read`.
- **Stable** : ID du projet + secret du projet. iMessage doit être activé sur le projet.

Les identifiants sont vérifiés tout de suite. S'ils sont révoqués plus tard, Home Assistant te redemandera une nouvelle clé.

<img src="docs/screenshots/03-succes.png" alt="Configuration réussie" width="600">

### Destinataires par défaut (facultatif)
*Configurer* sur l'intégration → un numéro au format international (`+33612345678`) ou un e-mail Apple ID par ligne. Chaque destinataire devient une entité `notify.*` utilisable avec l'action standard `notify.send_message`.

## Utilisation

### Action `photon_imessage.send_message`
```yaml
action: photon_imessage.send_message
data:
  to:
    - "+33612345678"
    - prenom@icloud.com
  title: Maison          # facultatif, mis en 1re ligne
  message: "La porte du garage est ouverte 🚪"
  # config_entry_id: ...  # seulement si tu as plusieurs comptes Photon
```
L'action peut renvoyer les identifiants des messages (`response_variable`).

> ⚠️ Le bloc ci-dessus est **une étape**, pas un script entier. Si tu le colles tel quel dans l'éditeur YAML d'un **script**, Home Assistant affiche `Message malformed: not a valid option at 'action'`. Un script complet ressemble à ça :
>
> ```yaml
> alias: Test iMessage
> sequence:
>   - action: photon_imessage.send_message
>     data:
>       to:
>         - "+33612345678"
>       message: "1212 test"
> mode: single
> ```
>
> Dans une automatisation, l'étape va sous `actions:`. Pour un test rapide, colle juste l'étape dans *Outils de développement → Actions* (mode YAML).

### Entité notify
```yaml
action: notify.send_message
target:
  entity_id: notify.photon_beta_2_0_maison_imessage_33612345678
data:
  message: "Alarme activée"
```

## Bon à savoir
- **Ligne partagée (Beta)** : Photon n'envoie qu'aux personnes qui ont un *assignment* sur la ligne **et qui lui ont déjà écrit** depuis. Sinon tu auras l'erreur `SHARED_LINE_INBOUND_REQUIRED` / `SHARED_LINE_NOT_ASSIGNED`. Avec une ligne dédiée, pas de restriction.
- **Stable en mode partagé** : messages directs uniquement (pas de groupes).
- Le texte est envoyé tel quel (texte brut, pas de Markdown).
- La version Stable a besoin de `grpcio` (installé automatiquement par Home Assistant).

## Logo
Le logo (bulle de message + maison + étincelle) est fourni dans `custom_components/photon_imessage/brand/`. Home Assistant 2026.x l'affiche tout seul dans la liste des intégrations et sur la page de l'appareil. Les sources vectorielles sont dans `docs/brand/`.

## Développement
```bash
pip install -r requirements_test.txt
python -m pytest
```
Les tests lancent un faux serveur REST (Beta) et un vrai serveur gRPC local (Stable) pour vérifier exactement ce qui part sur le réseau.

## Sources
- Docs Photon : https://photon.codes/docs/beta/get-started/introduction, https://photon.codes/docs/beta/api-reference/messages/send-a-message
- Client officiel Beta : [`@photon-ai/api`](https://www.npmjs.com/package/@photon-ai/api) et l'intégration de référence [`@photon-ai/openclaw`](https://www.npmjs.com/package/@photon-ai/openclaw)
- Stable : [`spectrum-ts`](https://github.com/photon-hq/spectrum-ts) / [`@spectrum-ts/imessage`](https://www.npmjs.com/package/@spectrum-ts/imessage) et les protos de [`@photon-ai/advanced-imessage`](https://www.npmjs.com/package/@photon-ai/advanced-imessage)

## Licence
MIT, voir [LICENSE](LICENSE).
