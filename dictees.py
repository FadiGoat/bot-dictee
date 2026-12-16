"""Génère des dictées ORIGINALES (une histoire différente par texte) avec l'API OpenAI.

  python generer_dictees.py --test          3 textes par niveau dans dictees_test/ (pour juger la qualité)
  python generer_dictees.py                 150 textes par niveau, écrits dans dictees/
  python generer_dictees.py --niveau impossible --nombre 20

Chaque texte reçoit un cadre, un ton et des mots imposés différents, puis il est vérifié
(nombre de phrases, longueur, mots imposés, ressemblance avec les autres textes) et relu
par un second appel « correcteur ». Le script reprend là où il s'est arrêté s'il est relancé.
"""
import argparse
import asyncio
import itertools
import os
import random
import re

from dotenv import load_dotenv
from openai import AsyncOpenAI

load_dotenv(override=True)
BASE = os.path.dirname(os.path.abspath(__file__))
MODELE = "gpt-6.1-terra"

PSEUDOS = ["Chad", "Besta", "Dreymora", "Seily", "Carbone", "Fadi", "Lonq", "Theynir",
           "Biotyc", "Cloporte", "Pierre Luinthre", "Rue", "Nomirago"]

NIVEAUX = {
    "facile": dict(titre="Facile", nb=5, mini=4, maxi=10, dernier=0, regle=(
        "Phrases courtes et simples. Présent et passé composé. Vocabulaire du quotidien. "
        "Accords simples (pluriel en -s, féminin en -e). Aucun mot rare.")),
    "moyen": dict(titre="Moyen", nb=5, mini=8, maxi=16, dernier=0, regle=(
        "Imparfait et passé composé. Pièges courants : homophones (a/à, et/est, on/ont, son/sont, "
        "ses/ces/c'est/s'est), accord du participe passé avec être, pluriels en -x, adjectifs.")),
    "difficile": dict(titre="Difficile", nb=5, mini=10, maxi=22, dernier=0, regle=(
        "Participes passés avec COD placé avant l'auxiliaire avoir, verbes pronominaux, "
        "quelque/quel que, subjonctif présent, adverbes en -ment, mots à doubles consonnes, "
        "accords après « la plupart », « tout le monde », « aucun d'eux ».")),
    "tres_difficile": dict(titre="Très difficile", nb=6, mini=12, maxi=26, dernier=18, regle=(
        "Passé simple, subjonctif imparfait, concordance des temps, participes passés délicats, "
        "tout/tous/toute, même, vocabulaire soutenu (mais réel), inversions, quoique/quoi que. "
        "La dernière phrase est nettement plus difficile et plus longue que les autres.")),
    "impossible": dict(titre="Impossible", nb=6, mini=14, maxi=46, dernier=30, regle=(
        "Niveau championnat d'orthographe. Plus-que-parfait du subjonctif, participes passés de verbes "
        "pronominaux avec COD antéposé, « quelque... que », « tout » devant adjectif, mots rares mais "
        "réels et orthographes piégeuses, homophones, inversions, propositions imbriquées. "
        "Les cinq premières phrases sont déjà difficiles ; la DERNIÈRE (30 à 45 mots) doit être un "
        "véritable monstre orthographique cumulant plusieurs de ces pièges, tout en restant "
        "grammaticalement irréprochable et compréhensible.")),
}

CADRES = """une brocante un dimanche matin|un déménagement sous la pluie|une panne d'électricité dans un immeuble|
un voyage en train de nuit|une randonnée en montagne|un marché de Noël|une fête foraine|un club de théâtre amateur|
une bibliothèque de quartier|une épicerie de village|un camping au bord d'un lac|un tournoi sur un serveur vocal|
une soirée jeux de société|un jardin partagé|une salle de sport|une kermesse d'école|une expédition en forêt|
un atelier de poterie|un concours de pâtisserie|une chasse au trésor|un voyage scolaire|un vieux grenier|
un phare isolé|un chantier de rénovation|une sortie à vélo|un feu d'artifice|un cours de cuisine|une sortie en bateau|
une nuit à la belle étoile|un salon du livre|un marathon|une visite de musée|un atelier de réparation de vélos|
un anniversaire surprise|une tempête de neige|une panne de voiture|un pique-nique raté|une répétition de concert|
un tournoi d'échecs|un laboratoire de sciences|une ferme pédagogique|un vide-grenier|un cinéma de quartier|
un observatoire astronomique|un atelier d'écriture|une traversée en ferry|une pêche à l'aube|un cirque ambulant|
une soirée karaoké|un stage de plongée|une visite de château|une grotte mystérieuse|une pépinière|
une fête de village|un robot de cuisine qui déraille|un lendemain de tempête|une cabane dans les arbres|
une équipe de football de quartier|un forum de discussion sur internet|un groupe de discussion entre amis""".replace("\n", "").split("|")
GENRES = ["comique", "mystérieux", "tendre", "plein de suspense", "nostalgique", "absurde", "poétique",
          "aventureux", "calme et descriptif", "inspirant", "ironique", "épique", "mélancolique", "enjoué"]

INTERDITS = re.compile(r"[«»\"()\[\]–—…\d]| - ")
MOT = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
SYSTEME_AUTEUR = ("Tu es un auteur de dictées françaises, rigoureux en orthographe et en grammaire. "
                  "Tu écris de courtes histoires cohérentes, avec un début, un développement et une fin, "
                  "dont les phrases s'enchaînent logiquement.")
SYSTEME_CORRECTEUR = ("Tu es un correcteur professionnel de français : orthographe, grammaire, conjugaison, "
                      "accords, ponctuation, et cohérence du sens.")


def contient(texte, mot):
    return re.search(rf"(?<!\w){re.escape(mot)}(?!\w)", texte) is not None


def choisir_mots():
    mots = random.sample(PSEUDOS, random.choice([3, 3, 4]))
    if random.random() < 0.15:
        mots.append("Foid")
    if random.random() < 0.15:
        mots.append("canthal tilt")
    random.shuffle(mots)
    return mots


def notes_mots(mots):
    notes = ["Les pseudos sont des prénoms de personnages (accorde-les au masculin singulier). "
             "N'invente AUCUN autre prénom ni nom propre : désigne les autres personnages par un nom commun."]
    if "Foid" in mots:
        notes.append("« Foid » est une insulte sexiste : le texte ne la mentionne que pour la condamner clairement.")
    if "canthal tilt" in mots:
        notes.append("« canthal tilt » désigne l'inclinaison de l'œil, notion à la mode sur internet : "
                     "traite-la avec recul et bienveillance.")
    if "Pierre Luinthre" in mots:
        notes.append("Pierre Luinthre est un personnage sympathique, jamais moqué ni accusé.")
    if "Rue" in mots or "Cloporte" in mots:
        notes.append("Rue et Cloporte sont des prénoms : n'emploie jamais les noms communs « rue » ni « cloporte ».")
    return " ".join(notes)


def prompt_auteur(niveau, mots, cadre, genre):
    n = NIVEAUX[niveau]
    dernier = f" La dernière phrase compte au moins {n['dernier']} mots." if n["dernier"] else ""
    return (f"Écris UNE dictée de {n['nb']} phrases.\n"
            f"Niveau : {n['titre']}. {n['regle']}\n"
            f"Chaque phrase compte de {n['mini']} à {n['maxi']} mots.{dernier}\n"
            f"Cadre : {cadre}. Ton : {genre}.\n"
            f"Mots imposés (à écrire exactement ainsi, majuscules comprises) : {' | '.join(mots)}\n"
            f"{notes_mots(mots)}\n"
            "Règles : une histoire qui a du sens du début à la fin ; des détails originaux, aucune formule toute faite ; "
            "pas de dialogue ni de guillemets, pas de chiffres, pas de parenthèses ni de tirets de pause ; "
            "ponctuation limitée à , . ; : ? ! ; apostrophe droite '.\n"
            "Réponds uniquement par les phrases, une par ligne, sans numéro, sans titre, sans commentaire.")


def prompt_correcteur(niveau, mots, phrases):
    n = NIVEAUX[niveau]
    return ("Voici une dictée à relire.\n" + "\n".join(phrases) + "\n\n"
            f"Elle compte {n['nb']} phrases, niveau {n['titre']}. Mots imposés à conserver tels quels : {' | '.join(mots)}.\n"
            "Vérifie qu'elle est parfaitement correcte (orthographe, accords, conjugaison, ponctuation) et qu'elle a du sens. "
            "Si elle est irréprochable, réponds exactement : OK\n"
            f"Sinon, réponds par la version corrigée : {n['nb']} lignes, une phrase par ligne, en modifiant le minimum. "
            "Ne supprime ni ne change jamais les mots imposés et ne simplifie pas la difficulté. "
            "Réécris toute phrase incohérente.")


def decouper(reponse):
    lignes = []
    for ligne in reponse.replace("’", "'").splitlines():
        ligne = re.sub(r"^\s*(?:\d+[.)]|[-•*])\s*", "", ligne).strip().strip('"')
        if ligne and not ligne.startswith("#"):
            lignes.append(ligne)
    return lignes


def verifier(phrases, niveau, mots):
    n = NIVEAUX[niveau]
    if len(phrases) != n["nb"]:
        return "nombre de phrases"
    for i, p in enumerate(phrases):
        if not re.search(r"[.!?]$", p) or INTERDITS.search(p):
            return "ponctuation ou caractères interdits"
        if not n["mini"] <= len(MOT.findall(p)) <= n["maxi"]:
            return "longueur de phrase"
    if len(MOT.findall(phrases[-1])) < n["dernier"]:
        return "dernière phrase trop courte"
    texte = " ".join(phrases)
    if not all(contient(texte, m) for m in mots):
        return "mot imposé absent"
    if any(contient(texte, m) for m in ("Foid", "canthal tilt") if m not in mots):
        return "mot spécial non demandé"
    if re.search(r"\b(rue|cloporte|cloportes)\b", texte):
        return "nom commun rue/cloporte"
    return None


def cle(phrase):
    return " ".join(MOT.findall(phrase.lower()))


def empreinte(phrases):
    ws = [m.lower() for m in MOT.findall(" ".join(phrases))]
    return {tuple(ws[i:i + 4]) for i in range(len(ws) - 3)}


class Etat:
    def __init__(self):
        self.ngrammes, self.phrases = set(), set()
        self.verrou = asyncio.Lock()
        self.refus = {}

    def ajouter(self, phrases):
        self.ngrammes |= empreinte(phrases)
        self.phrases |= {cle(p) for p in phrases}

    def trop_proche(self, phrases):
        if any(cle(p) in self.phrases for p in phrases):
            return True
        emp = empreinte(phrases)
        return len(emp & self.ngrammes) / max(1, len(emp)) > 0.20

    def noter(self, raison):
        self.refus[raison] = self.refus.get(raison, 0) + 1


async def demander(client, modele, systeme, utilisateur):
    for essai in range(6):
        try:
            r = await client.chat.completions.create(
                model=modele, messages=[{"role": "system", "content": systeme},
                                        {"role": "user", "content": utilisateur}])
            return r.choices[0].message.content or ""
        except Exception as e:
            nom = type(e).__name__
            if nom == "AuthenticationError":
                raise SystemExit("Clé OpenAI refusée (401) : vérifie OPENAI_API_KEY dans le .env.")
            if nom in ("NotFoundError", "BadRequestError", "PermissionDeniedError"):
                raise SystemExit(f"Requête refusée ({nom}). Essaie un autre modèle avec --modele. Détail : {e}")
            await asyncio.sleep(2 ** essai)
    raise RuntimeError("API injoignable après plusieurs essais")


async def fabriquer(client, modele, niveau, etat, demande):
    mots, cadre, genre = demande
    for _ in range(3):
        brut = decouper(await demander(client, modele, SYSTEME_AUTEUR, prompt_auteur(niveau, mots, cadre, genre)))
        erreur = verifier(brut, niveau, mots)
        if erreur:
            etat.noter(erreur)
            continue
        rep = (await demander(client, modele, SYSTEME_CORRECTEUR, prompt_correcteur(niveau, mots, brut))).strip()
        if rep.strip(" .!").upper() != "OK":
            brut = decouper(rep)
            erreur = verifier(brut, niveau, mots)
            if erreur:
                etat.noter("correcteur : " + erreur)
                continue
        async with etat.verrou:
            if etat.trop_proche(brut):
                etat.noter("trop proche d'un autre texte")
                continue
            etat.ajouter(brut)
        return brut
    return None


async def generer_niveau(client, args, niveau, etat, sortie):
    chemin = os.path.join(sortie, f"{niveau}.nouveau.txt")
    deja = []
    if os.path.exists(chemin):
        deja = [b.strip().splitlines() for b in re.split(r"\n\s*\n", open(chemin, encoding="utf-8").read()) if b.strip()]
    cible = args.nombre
    combos = list(itertools.product(CADRES, GENRES))
    random.shuffle(combos)
    suite = iter(combos)
    reserves = len(deja)
    verrou = asyncio.Lock()

    async def ouvrier():
        nonlocal reserves
        while True:
            async with verrou:
                if reserves >= cible:
                    return
                reserves += 1
                cadre, genre = next(suite)
            texte = await fabriquer(client, args.modele, niveau, etat, (choisir_mots(), cadre, genre))
            async with verrou:
                if texte is None:
                    reserves -= 1
                    continue
                deja.append(texte)
                with open(chemin, "a", encoding="utf-8") as f:
                    f.write("\n".join(texte) + "\n\n")
                print(f"[{NIVEAUX[niveau]['titre']}] {len(deja)}/{cible}", flush=True)

    await asyncio.gather(*(ouvrier() for _ in range(args.parallele)))
    return deja


async def principal(args):
    client = AsyncOpenAI()
    sortie = os.path.join(BASE, "dictees_test" if args.test else "dictees")
    os.makedirs(sortie, exist_ok=True)
    etat = Etat()
    for fichier in os.listdir(sortie):   # reprise : les textes déjà générés comptent pour la ressemblance
        if fichier.endswith(".nouveau.txt"):
            for bloc in re.split(r"\n\s*\n", open(os.path.join(sortie, fichier), encoding="utf-8").read()):
                if bloc.strip():
                    etat.ajouter(bloc.strip().splitlines())
    for niveau in (list(NIVEAUX) if args.niveau == "tous" else [args.niveau]):
        textes = await generer_niveau(client, args, niveau, etat, sortie)
        if len(textes) >= args.nombre and not args.test:
            with open(os.path.join(sortie, f"{niveau}.txt"), "w", encoding="utf-8") as f:
                f.write("\n\n".join("\n".join(t) for t in textes[:args.nombre]) + "\n")
            print(f"✅ {niveau}.txt écrit ({args.nombre} textes)")
        if args.test:
            print(f"\n===== {NIVEAUX[niveau]['titre']} =====")
            for t in textes:
                print("\n".join(t) + "\n")
    if etat.refus:
        print("Textes refusés par les vérifications (puis refaits) :", etat.refus)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--niveau", default="tous", choices=["tous", *NIVEAUX])
    p.add_argument("--nombre", type=int, default=None, help="textes par niveau (150, ou 3 avec --test)")
    p.add_argument("--modele", default=MODELE)
    p.add_argument("--parallele", type=int, default=6)
    p.add_argument("--test", action="store_true", help="3 textes par niveau dans dictees_test/")
    a = p.parse_args()
    a.nombre = a.nombre or (3 if a.test else 150)
    asyncio.run(principal(a))
