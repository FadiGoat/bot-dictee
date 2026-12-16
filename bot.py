import asyncio
import os
import random
import re
import tempfile

import discord
from discord import app_commands
from dotenv import load_dotenv
from openai import AsyncOpenAI

load_dotenv()
tts = AsyncOpenAI()   # lit OPENAI_API_KEY

# Même TTS que macron-direct : OpenAI tts-1
VOIX = os.environ.get("OPENAI_TTS_VOICE", "fable")   # alloy, echo, fable, onyx, nova, shimmer
VITESSE = 0.7                 # 1 = normal, plus petit = plus lent (0.25 à 4)
PAUSE_RELECTURE = 1           # secondes entre les deux lectures
SECONDES_PAR_MOT = 1.0        # temps pour écrire, avant la phrase suivante
VITESSE_DERNIERE = 0.5        # vitesse de la toute dernière lecture, encore plus lente
# (nombre de mots maximum, nombre de lectures) : plus la phrase est longue, plus elle est répétée
LECTURES = [(8, 1), (998, 2), (999, 3)]
DELAI_REPETITION = 20       # secondes pour choisir la phrase à réécouter

# Textes dans le dossier dictees/ : un fichier par niveau, une phrase par ligne,
# une ligne vide entre deux dictées
NIVEAUX = {"facile": "Facile", "moyen": "Moyen", "difficile": "Difficile",
           "tres_difficile": "Très difficile", "impossible": "Impossible"}
DOSSIER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dictees")
DICTEES = {}
for cle in NIVEAUX:
    with open(os.path.join(DOSSIER, f"{cle}.txt"), encoding="utf-8") as f:
        # Une ligne "vide" qui contient un espace compte aussi comme séparateur
        DICTEES[cle] = [[l.strip() for l in bloc.strip().splitlines()]
                        for bloc in re.split(r"\n\s*\n", f.read()) if bloc.strip()]
CHOIX_NIVEAUX = [app_commands.Choice(name=nom, value=cle) for cle, nom in NIVEAUX.items()]


# Mots dont l'orthographe exacte est annoncée avant la dictée
MOTS_SPECIAUX = ["Chad", "Besta", "Dreymora", "Seily", "Carbone", "Fadi",
                 "Lonq", "Foid", "canthal tilt", "Theynir", "Biotyc",
                 "Cloporte", "Pierre Luinthre", "Rue", "Nomirago"]


# ---------- Correction ----------
def mots(texte: str) -> list[str]:
    """Découpe en mots. La ponctuation est ignorée, les accents et majuscules comptent."""
    texte = texte.replace("’", "'").replace("œ", "oe").replace("Œ", "Oe")
    return re.findall(r"[^\W_]+(?:['-][^\W_]+)*", texte)


def corriger(reference: str, copie: str):
    """Aligne les deux textes mot à mot (distance de Levenshtein) et liste les fautes."""
    a, b = mots(reference), mots(copie)
    d = [[i + j if i * j == 0 else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j - 1] + (a[i - 1] != b[j - 1]),
                          d[i - 1][j] + 1, d[i][j - 1] + 1)
    fautes, i, j = [], len(a), len(b)
    while i or j:
        if i and j and d[i][j] == d[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            if a[i - 1] != b[j - 1]:
                fautes.append(f"~~{b[j - 1]}~~ → **{a[i - 1]}**")
            i, j = i - 1, j - 1
        elif i and d[i][j] == d[i - 1][j] + 1:
            fautes.append(f"mot oublié : **{a[i - 1]}**")
            i -= 1
        else:
            fautes.append(f"mot en trop : ~~{b[j - 1]}~~")
            j -= 1
    return fautes[::-1]


# ---------- Audio ----------
def avec_ponctuation(phrase: str) -> str:
    """Pour la 2e lecture : la voix prononce la ponctuation."""
    noms = {",": "virgule", ".": "point", ";": "point virgule", ":": "deux points",
            "?": "point d'interrogation", "!": "point d'exclamation"}
    return re.sub(r"\s*([,.;:?!])", lambda m: f", {noms[m.group(1)]},", phrase)


# Mot écrit : ce que la voix doit lire (n'affecte pas la correction)
PRONONCIATION = {"Foid": "foïde"}


async def synthese(texte: str, chemin: str, vitesse: float = VITESSE):
    for mot, son in PRONONCIATION.items():
        texte = re.sub(rf"\b{re.escape(mot)}\b", son, texte, flags=re.IGNORECASE)
    async with tts.audio.speech.with_streaming_response.create(
            model="tts-1", voice=VOIX, input=texte, speed=vitesse) as reponse:
        await reponse.stream_to_file(chemin)


def nombre_lectures(phrase: str) -> int:
    nb = len(mots(phrase))
    return next(k for seuil, k in LECTURES if nb <= seuil)


async def preparer(phrase: str, dossier: str, n: int) -> list[str]:
    """Génère les lectures : la 1re naturelle, les suivantes avec la ponctuation,
    la dernière plus lente."""
    k = nombre_lectures(phrase)
    if k == 1:   # une seule lecture : avec la ponctuation, à vitesse normale
        versions = [(avec_ponctuation(phrase), VITESSE)]
    else:
        versions = ([(phrase, VITESSE)] + [(avec_ponctuation(phrase), VITESSE)] * (k - 2)
                    + [(avec_ponctuation(phrase), VITESSE_DERNIERE)])
    chemins = [os.path.join(dossier, f"{n}_{i}.mp3") for i in range(k)]
    await asyncio.gather(*(synthese(t, c, v) for (t, v), c in zip(versions, chemins)))
    return chemins


class Repetition(discord.ui.View):
    """Un seul clic en tout : la première phrase choisie est répétée, puis les boutons se bloquent."""
    def __init__(self, joueurs: set, nb: int):
        super().__init__(timeout=DELAI_REPETITION)
        self.joueurs, self.choix = joueurs, None
        for i in range(nb):
            bouton = discord.ui.Button(label=f"Phrase {i + 1}", emoji="🔁",
                                       style=discord.ButtonStyle.secondary)
            bouton.callback = self.choisir(i)
            self.add_item(bouton)

    def choisir(self, i: int):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id not in self.joueurs:
                await interaction.response.send_message("Tu ne participes pas.", ephemeral=True)
            elif self.choix is not None:
                await interaction.response.send_message("Une phrase a déjà été choisie.", ephemeral=True)
            else:
                self.choix = i
                for b in self.children:
                    b.disabled = True
                await interaction.response.edit_message(
                    content=f"🔁 {interaction.user.mention} réécoute la phrase {i + 1}.", view=self)
                self.stop()
        return callback


async def proposer_repetition(salon, vc, fichiers: list, joueurs: set):
    vue = Repetition(joueurs, len(fichiers))
    message = await salon.send(
        f"🔁 Tu peux réécouter **une seule phrase, une seule fois** ({DELAI_REPETITION} s pour choisir).",
        view=vue)
    try:
        await vue.wait()
    finally:
        vue.stop()
        for b in vue.children:
            b.disabled = True
        if vue.choix is None:
            await message.edit(content="⏩ Aucune phrase répétée.", view=vue)
    if vue.choix is not None:
        phrase, lectures = fichiers[vue.choix]
        await jouer(vc, lectures[-1])   # la lecture la plus lente
        await asyncio.sleep(len(mots(phrase)) * SECONDES_PAR_MOT)


async def jouer(vc: discord.VoiceClient, chemin: str):
    fini = asyncio.Event()
    boucle = asyncio.get_running_loop()
    erreurs = []

    def apres(erreur):
        if erreur:
            erreurs.append(erreur)
        boucle.call_soon_threadsafe(fini.set)

    vc.play(discord.FFmpegPCMAudio(chemin, options="-af loudnorm=I=-14:TP=-1.5"), after=apres)
    await asyncio.wait_for(fini.wait(), timeout=90)
    if erreurs:
        raise erreurs[0]


# ---------- Interface ----------
class Invitation(discord.ui.View):
    def __init__(self, adversaire: discord.Member):
        super().__init__(timeout=60)
        self.adversaire = adversaire
        self.reponse = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.adversaire.id:
            await interaction.response.send_message("Ce duel n'est pas pour toi !", ephemeral=True)
            return False
        return True

    async def repondre(self, interaction, accepte: bool):
        self.reponse = accepte
        texte = "✅ Duel accepté !" if accepte else "❌ Duel refusé."
        await interaction.response.edit_message(content=texte, view=None)
        self.stop()

    @discord.ui.button(label="Accepter", style=discord.ButtonStyle.success)
    async def accepter(self, interaction, _):
        await self.repondre(interaction, True)

    @discord.ui.button(label="Refuser", style=discord.ButtonStyle.danger)
    async def refuser(self, interaction, _):
        await self.repondre(interaction, False)


class Copie(discord.ui.Modal, title="Ta dictée"):
    texte = discord.ui.TextInput(label="Recopie ta dictée ici",
                                 style=discord.TextStyle.paragraph, max_length=2000)

    def __init__(self, vue):
        super().__init__()
        self.vue = vue

    async def on_submit(self, interaction):
        self.vue.copies.setdefault(interaction.user.id, self.texte.value)
        await interaction.response.send_message("📨 Copie reçue !", ephemeral=True)
        if len(self.vue.copies) == len(self.vue.joueurs):
            self.vue.stop()


class Rendu(discord.ui.View):
    """Le formulaire est privé : l'adversaire ne peut pas copier."""
    def __init__(self, joueurs: set[int]):
        super().__init__(timeout=300)
        self.joueurs = joueurs
        self.copies: dict[int, str] = {}

    @discord.ui.button(label="Envoyer ma copie", style=discord.ButtonStyle.primary)
    async def envoyer(self, interaction, _):
        if interaction.user.id not in self.joueurs:
            await interaction.response.send_message("Tu ne participes pas.", ephemeral=True)
        elif interaction.user.id in self.copies:
            await interaction.response.send_message("Tu as déjà rendu ta copie.", ephemeral=True)
        else:
            await interaction.response.send_modal(Copie(self))


# ---------- Bot ----------
class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.parties: dict[int, tuple] = {}   # serveur -> (tâche, ids des joueurs)

    async def setup_hook(self):
        self.tree.add_command(dictee)
        await self.tree.sync()


bot = Bot()
dictee = app_commands.Group(name="dictée", description="Jeux de dictée", guild_only=True)


async def lancer(interaction: discord.Interaction, partie, joueurs: set):
    """Un bot ne peut être que dans un seul vocal par serveur."""
    guild = interaction.guild
    if guild.id in bot.parties:
        partie.close()
        await interaction.response.send_message("Une dictée est déjà en cours.", ephemeral=True)
        return
    tache = asyncio.create_task(partie)
    bot.parties[guild.id] = (tache, joueurs)
    try:
        await tache
    except asyncio.CancelledError:
        await interaction.channel.send("🛑 Dictée annulée.")
    except Exception as e:
        print(f"Erreur pendant la dictée : {e!r}")
        await interaction.channel.send(
            f"⚠️ La dictée a été interrompue : **{type(e).__name__}** (détails dans la console du bot).")
    finally:
        bot.parties.pop(guild.id, None)


@dictee.command(name="duel", description="Défie quelqu'un en dictée")
@app_commands.describe(adversaire="La personne à défier", niveau="Difficulté (Moyen par défaut)")
@app_commands.choices(niveau=CHOIX_NIVEAUX)
async def duel(interaction: discord.Interaction, adversaire: discord.Member,
               niveau: app_commands.Choice[str] = None):
    if adversaire.bot or adversaire.id == interaction.user.id:
        await interaction.response.send_message("Choisis un autre joueur.", ephemeral=True)
        return
    await lancer(interaction, partie_duel(interaction, adversaire, niveau.value if niveau else "moyen"),
                 {interaction.user.id, adversaire.id})


@dictee.command(name="groupe", description="Lance une dictée à plusieurs")
@app_commands.describe(solo="True pour jouer seul (test)", niveau="Difficulté (Moyen par défaut)")
@app_commands.choices(niveau=CHOIX_NIVEAUX)
async def groupe(interaction: discord.Interaction, niveau: app_commands.Choice[str] = None,
                 joueur1: discord.Member = None,
                 joueur2: discord.Member = None, joueur3: discord.Member = None,
                 joueur4: discord.Member = None, joueur5: discord.Member = None,
                 joueur6: discord.Member = None, joueur7: discord.Member = None,
                 joueur8: discord.Member = None, joueur9: discord.Member = None,
                 solo: bool = False):
    choisis = [interaction.user, joueur1, joueur2, joueur3, joueur4,
               joueur5, joueur6, joueur7, joueur8, joueur9]
    # Enlève les vides, les bots et les doublons
    membres = list({m.id: m for m in choisis if m and not m.bot}.values())
    minimum = 1 if solo else 2
    if len(membres) < minimum:
        await interaction.response.send_message(
            "Il faut au moins un autre joueur (ou solo:True pour tester).", ephemeral=True)
        return
    await lancer(interaction, partie_groupe(interaction, membres, minimum, niveau.value if niveau else "moyen"),
                 {m.id for m in membres})


@dictee.command(name="stop", description="Annule la dictée en cours")
async def stop(interaction: discord.Interaction):
    partie = bot.parties.get(interaction.guild_id)
    if not partie:
        await interaction.response.send_message("Aucune dictée en cours.", ephemeral=True)
        return
    tache, joueurs = partie
    # Réservé aux participants et aux modérateurs
    if interaction.user.id not in joueurs and not interaction.user.guild_permissions.manage_channels:
        await interaction.response.send_message("Tu ne peux pas arrêter cette dictée.", ephemeral=True)
        return
    await interaction.response.send_message("Arrêt demandé.", ephemeral=True)
    tache.cancel()


async def partie_groupe(interaction: discord.Interaction, membres: list, minimum: int, niveau: str):
    mentions = " ".join(m.mention for m in membres)
    await interaction.response.send_message(f"👥 Dictée de groupe : {mentions}")
    await dictee_vocale(interaction, membres, minimum, niveau)


async def partie_duel(interaction: discord.Interaction, adversaire: discord.Member, niveau: str):
    auteur = interaction.user
    invitation = Invitation(adversaire)
    await interaction.response.send_message(
        f"{adversaire.mention}, {auteur.mention} te défie en dictée ! (60 s pour répondre)",
        view=invitation)
    try:
        await invitation.wait()
    except asyncio.CancelledError:
        invitation.stop()
        await interaction.edit_original_response(view=None)
        raise
    if not invitation.reponse:
        if invitation.reponse is None:
            await interaction.edit_original_response(content="⌛ Invitation expirée.", view=None)
        return
    await dictee_vocale(interaction, [auteur, adversaire], 2, niveau)


async def deplacer(guild: discord.Guild, membres: list, vocal: discord.VoiceChannel) -> dict:
    """Déplace les joueurs déjà en vocal et retient leur salon d'origine (id -> salon).
    Permission « Déplacer des membres » requise."""
    deplaces = {}
    for m in membres:
        reel = guild.get_member(m.id)
        if reel and reel.voice and reel.voice.channel:
            origine = reel.voice.channel
            try:
                await reel.move_to(vocal)
                deplaces[m.id] = origine
            except discord.Forbidden:
                print("Déplacement impossible : donne la permission « Déplacer des membres » au bot.")
            except discord.HTTPException as e:
                print(f"Déplacement raté pour {m} : {e!r}")
    return deplaces


async def ramener(guild: discord.Guild, origines: dict, vocal: discord.VoiceChannel):
    """Renvoie chaque joueur encore dans le salon de dictée vers son salon d'origine."""
    for id_membre, origine in origines.items():
        reel = guild.get_member(id_membre)
        if reel and reel.voice and reel.voice.channel == vocal:
            try:
                await reel.move_to(origine)
            except discord.HTTPException as e:   # salon supprimé, plein ou inaccessible
                print(f"Retour impossible pour {reel} : {e!r}")


async def dictee_vocale(interaction: discord.Interaction, membres: list, minimum: int = 2,
                        niveau: str = "moyen"):
    guild, salon = interaction.guild, interaction.channel
    mentions = " ".join(m.mention for m in membres)

    # Salon vocal réservé aux participants
    acces = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)
    droits = {guild.default_role: discord.PermissionOverwrite(connect=False), guild.me: acces}
    droits.update({m: acces for m in membres})
    vocal = await guild.create_voice_channel(
        f"dictée-de-{interaction.user.display_name}"[:100],
        category=salon.category, overwrites=droits)
    vc, delai, origines = None, 30, {}
    try:
        vc = await vocal.connect(self_deaf=True)
        joueurs = {m.id for m in membres}
        deplaces = await deplacer(guild, membres, vocal)
        origines.update(deplaces)
        absents = [m.mention for m in membres if m.id not in deplaces]
        if absents:
            await salon.send(f"{' '.join(absents)} rejoignez {vocal.mention} (3 min max).")
        else:
            await salon.send(f"🎧 Tout le monde a été déplacé dans {vocal.mention}.")

        # Attente des joueurs : on démarre sans les absents après 3 min
        for _ in range(180):
            if joueurs <= set(vocal.voice_states):
                break
            await asyncio.sleep(1)
        else:
            joueurs &= set(vocal.voice_states)
            membres = [m for m in membres if m.id in joueurs]
            if len(membres) < minimum:
                await salon.send("⌛ Pas assez de joueurs, dictée annulée.")
                return
            mentions = " ".join(m.mention for m in membres)

        phrases = random.choice(DICTEES[niveau])
        with tempfile.TemporaryDirectory() as dossier:
            # Tout l'audio est généré avant, pour éviter les blancs
            fichiers = []
            for n, phrase in enumerate(phrases):
                fichiers.append((phrase, await preparer(phrase, dossier, n)))
            texte = " ".join(phrases)
            presents = [m for m in MOTS_SPECIAUX if re.search(rf"\b{m}\b", texte)]
            annonce = f"📝 Niveau **{NIVEAUX[niveau]}**. Préparez-vous, la dictée commence dans 10 secondes."
            if presents:
                annonce += "\n✏️ Orthographe à respecter : " + ", ".join(f"**{m}**" for m in presents)
            await salon.send(annonce)
            await asyncio.sleep(10)

            # 4. Plus la phrase est longue, plus elle est lue de fois (la dernière, plus lentement)
            for n, (phrase, lectures) in enumerate(fichiers, 1):
                await salon.send(f"🔊 Phrase {n}/{len(fichiers)}")
                for i, chemin in enumerate(lectures):
                    if i:
                        await asyncio.sleep(PAUSE_RELECTURE)
                    await jouer(vc, chemin)
                await asyncio.sleep(len(mots(phrase)) * SECONDES_PAR_MOT)   # temps pour écrire

            # Une dernière écoute possible, avant l'envoi des copies
            await proposer_repetition(salon, vc, fichiers, joueurs)

        # 5. Rendu des copies
        rendu = Rendu(joueurs)
        message = await salon.send(
            f"✍️ Terminé ! {mentions}, envoyez vos copies (5 min max).",
            view=rendu)
        try:
            await rendu.wait()
        finally:
            rendu.stop()
            await message.edit(view=None)

        # 6. Correction et résultats
        reference = " ".join(phrases)
        scores = {}
        for joueur in membres:
            copie = rendu.copies.get(joueur.id)
            if copie is None:
                await salon.send(f"🚫 {joueur.mention} n'a pas rendu de copie.")
                continue
            fautes = corriger(reference, copie)
            scores[joueur] = len(fautes)
            detail = "\n".join(fautes) or "Aucune faute, bravo !"
            await salon.send(embed=discord.Embed(
                title=f"{joueur.display_name} : {max(0, 20 - len(fautes))}/20 ({len(fautes)} faute(s))",
                description=detail[:4000]))

        if not scores:
            verdict = "Personne n'a rendu de copie."
        else:
            classement = sorted(scores.items(), key=lambda x: x[1])
            lignes = []
            for joueur, nb in classement:
                rang = 1 + sum(autre < nb for autre in scores.values())  # ex æquo
                lignes.append(f"**{rang}.** {joueur.mention} : {nb} faute(s)")
            verdict = "🏆 **Classement**\n" + "\n".join(lignes)
        await salon.send(verdict)
        await salon.send(f"**Texte correct :** {reference}")
    except asyncio.CancelledError:
        delai = 0
        raise
    finally:
        # 7. Nettoyage : après 30 s, ou tout de suite avec /dictée stop
        try:
            await ramener(guild, origines, vocal)   # les joueurs retournent où ils étaient
            await asyncio.sleep(delai)
        finally:
            if vc:
                await vc.disconnect(force=True)
            await vocal.delete()


bot.run(os.environ["DISCORD_TOKEN"])