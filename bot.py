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

# Textes dans dictees.txt : une phrase par ligne, une ligne vide entre deux dictées
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dictees.txt"),
          encoding="utf-8") as f:
    DICTEES = [bloc.strip().splitlines() for bloc in f.read().split("\n\n") if bloc.strip()]


# Mots dont l'orthographe exacte est annoncée avant la dictée
MOTS_SPECIAUX = ["Chad", "Besta", "Dreymora", "Seily", "Carbone", "Fadi",
                 "Lonq", "Foid", "canthal tilt", "Theynir", "Biotyc"]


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


async def synthese(texte: str, chemin: str):
    for mot, son in PRONONCIATION.items():
        texte = re.sub(rf"\b{re.escape(mot)}\b", son, texte, flags=re.IGNORECASE)
    async with tts.audio.speech.with_streaming_response.create(
            model="tts-1", voice=VOIX, input=texte, speed=VITESSE) as reponse:
        await reponse.stream_to_file(chemin)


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
        await interaction.channel.send("⚠️ La dictée a été interrompue (voir la console du bot).")
    finally:
        bot.parties.pop(guild.id, None)


@dictee.command(name="duel", description="Défie quelqu'un en dictée")
@app_commands.describe(adversaire="La personne à défier")
async def duel(interaction: discord.Interaction, adversaire: discord.Member):
    if adversaire.bot or adversaire.id == interaction.user.id:
        await interaction.response.send_message("Choisis un autre joueur.", ephemeral=True)
        return
    await lancer(interaction, partie_duel(interaction, adversaire),
                 {interaction.user.id, adversaire.id})


@dictee.command(name="groupe", description="Lance une dictée à plusieurs")
@app_commands.describe(solo="True pour jouer seul (test)")
async def groupe(interaction: discord.Interaction, joueur1: discord.Member = None,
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
    await lancer(interaction, partie_groupe(interaction, membres, minimum), {m.id for m in membres})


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


async def partie_groupe(interaction: discord.Interaction, membres: list, minimum: int):
    mentions = " ".join(m.mention for m in membres)
    await interaction.response.send_message(f"👥 Dictée de groupe : {mentions}")
    await dictee_vocale(interaction, membres, minimum)


async def partie_duel(interaction: discord.Interaction, adversaire: discord.Member):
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
    await dictee_vocale(interaction, [auteur, adversaire])


async def dictee_vocale(interaction: discord.Interaction, membres: list, minimum: int = 2):
    guild, salon = interaction.guild, interaction.channel
    mentions = " ".join(m.mention for m in membres)

    # Salon vocal réservé aux participants
    acces = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)
    droits = {guild.default_role: discord.PermissionOverwrite(connect=False), guild.me: acces}
    droits.update({m: acces for m in membres})
    vocal = await guild.create_voice_channel(
        f"dictée-de-{interaction.user.display_name}"[:100],
        category=salon.category, overwrites=droits)
    vc, delai = None, 30
    try:
        vc = await vocal.connect(self_deaf=True)
        joueurs = {m.id for m in membres}
        await salon.send(f"{mentions} rejoignez {vocal.mention} (3 min max).")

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

        phrases = random.choice(DICTEES)
        with tempfile.TemporaryDirectory() as dossier:
            # Tout l'audio est généré avant, pour éviter les blancs
            fichiers = []
            for n, phrase in enumerate(phrases):
                lecture1 = os.path.join(dossier, f"{n}a.mp3")
                lecture2 = os.path.join(dossier, f"{n}b.mp3")
                await asyncio.gather(synthese(phrase, lecture1),
                                     synthese(avec_ponctuation(phrase), lecture2))
                fichiers.append((phrase, lecture1, lecture2))
            texte = " ".join(phrases)
            presents = [m for m in MOTS_SPECIAUX if re.search(rf"\b{m}\b", texte)]
            annonce = "📝 Préparez-vous, la dictée commence dans 10 secondes."
            if presents:
                annonce += "\n✏️ Orthographe à respecter : " + ", ".join(f"**{m}**" for m in presents)
            await salon.send(annonce)
            await asyncio.sleep(10)

            # 4. Chaque phrase est lue deux fois
            for n, (phrase, lecture1, lecture2) in enumerate(fichiers, 1):
                await salon.send(f"🔊 Phrase {n}/{len(fichiers)}")
                await jouer(vc, lecture1)
                await asyncio.sleep(PAUSE_RELECTURE)
                await jouer(vc, lecture2)
                await asyncio.sleep(len(mots(phrase)) * SECONDES_PAR_MOT)   # temps pour écrire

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
            await asyncio.sleep(delai)
        finally:
            if vc:
                await vc.disconnect(force=True)
            await vocal.delete()


bot.run(os.environ["DISCORD_TOKEN"])