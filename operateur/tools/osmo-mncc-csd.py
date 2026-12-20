#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""osmo-mncc-csd : aiguilleur MNCC, les appels data (CSD) restent ici, la voix part vers Asterisk.

    osmo-msc  <-- /tmp/msc_mncc -->  osmo-mncc-csd  <-- /tmp/msc_mncc_sip -->  osmo-sip-connector

Le MSC est en « mncc external » : il donne TOUS ses appels au programme branché sur son socket
MNCC. osmo-sip-connector et Asterisk ne savent porter que de la voix. Ce programme se met entre
les deux : il lit la « bearer capability » de chaque SETUP, laisse passer tel quel tout ce qui est
voix (dans les deux sens, octet pour octet) et garde pour lui les appels data :

  * vers un numéro de service (--service 9600=accueil ...) : un modem V.110 côté hôte, qui parle
    RTP CLEARMODE (RFC 4040) avec osmo-mgw, comme le ferait l'IWF d'un vrai réseau ;
  * vers un autre abonné : un second appel vers lui, et les deux flux RTP du MGW reliés l'un à
    l'autre (ce que fait le MNCC interne du MSC, que le mode externe n'a pas).

Tout est dans ce fichier, sans dépendance hors Python 3 ; libosmotrau (RA2) est prise par ctypes
si elle est là, sinon le repli en Python fait la même chose.
"""
import argparse
import ctypes
import errno
import os
import random
import re
import selectors
import socket
import struct
import sys
import time

# ---------------------------------------------------------------------------------------------
# MNCC (osmo-msc include/osmocom/msc/mncc.h, version 8 du socket)
# ---------------------------------------------------------------------------------------------
MNCC_SETUP_REQ, MNCC_SETUP_IND, MNCC_SETUP_RSP, MNCC_SETUP_CNF = 0x0101, 0x0102, 0x0103, 0x0104
MNCC_SETUP_COMPL_REQ, MNCC_SETUP_COMPL_IND = 0x0105, 0x0106
MNCC_CALL_CONF_IND, MNCC_CALL_PROC_REQ, MNCC_PROGRESS_REQ = 0x0107, 0x0108, 0x0109
MNCC_ALERT_REQ, MNCC_ALERT_IND = 0x010a, 0x010b
MNCC_DISC_REQ, MNCC_DISC_IND = 0x010e, 0x010f
MNCC_REL_REQ, MNCC_REL_IND, MNCC_REL_CNF = 0x0110, 0x0111, 0x0112
MNCC_START_DTMF_IND, MNCC_START_DTMF_REJ = 0x0115, 0x0117
MNCC_STOP_DTMF_IND, MNCC_STOP_DTMF_RSP = 0x0118, 0x0119
MNCC_MODIFY_IND, MNCC_MODIFY_REJ = 0x011b, 0x011e
MNCC_HOLD_IND, MNCC_HOLD_REJ = 0x011f, 0x0121
MNCC_RETRIEVE_IND, MNCC_RETRIEVE_REJ = 0x0122, 0x0124
MNCC_REJ_REQ, MNCC_REJ_IND = 0x0127, 0x0128
MNCC_BRIDGE, MNCC_RTP_CREATE, MNCC_RTP_CONNECT, MNCC_RTP_FREE = 0x0200, 0x0204, 0x0205, 0x0206
MNCC_SOCKET_HELLO = 0x0400
MNCC_SOCK_VERSION = 8

NOMS = {v: k for k, v in list(globals().items()) if k.startswith("MNCC_") and isinstance(v, int) and v > 0xff}

MNCC_F_BEARER_CAP, MNCC_F_CALLED, MNCC_F_CALLING, MNCC_F_CAUSE = 0x0001, 0x0002, 0x0004, 0x0020

BCAP_SPEECH = 0                       # enum gsm48_bcap_itcap ; tout le reste (UDI, 3,1 kHz, fax) est data
UR_DEBIT = {1: 300, 2: 1200, 3: 2400, 4: 4800, 5: 9600}     # enum gsm48_bcap_user_rate
PARITE = {0: "O", 2: "E", 3: "N", 4: "0", 5: "1"}            # enum gsm48_bcap_parity

CAUSE_LOC_PRN_S_LU = 1                # GSM48_CAUSE_LOC_PRN_S_LU
CAUSE_NORMAL, CAUSE_BUSY, CAUSE_DEST_OOO = 16, 17, 27
CAUSE_BEARER_UNAVAIL, CAUSE_RESOURCE_UNAVAIL = 58, 47

I, U32, U8 = ctypes.c_int, ctypes.c_uint32, ctypes.c_uint8


class BcapData(ctypes.Structure):
    _fields_ = [("rate_adaption", I), ("sig_access", I), ("async_", I), ("nr_stop_bits", I), ("nr_data_bits", I),
                ("user_rate", I), ("parity", I), ("interm_rate", I), ("transp", I), ("modem_type", I)]


class BearerCap(ctypes.Structure):
    _fields_ = [("transfer", I), ("mode", I), ("coding", I), ("radio", I), ("speech_ctm", I),
                ("speech_ver", I * 8), ("data", BcapData)]


class Numero(ctypes.Structure):
    _fields_ = [("type", I), ("plan", I), ("present", I), ("screen", I), ("number", ctypes.c_char * 33)]


class Cause(ctypes.Structure):
    _fields_ = [("location", I), ("coding", I), ("rec", I), ("rec_val", I), ("value", I), ("diag_len", I),
                ("diag", ctypes.c_char * 32)]


class Progress(ctypes.Structure):
    _fields_ = [("coding", I), ("location", I), ("descr", I)]


class UserUser(ctypes.Structure):
    _fields_ = [("proto", I), ("info", ctypes.c_char * 129)]


class Facility(ctypes.Structure):
    _fields_ = [("len", I), ("info", ctypes.c_char * 128)]


class CcCap(ctypes.Structure):
    _fields_ = [("dtmf", I), ("pcp", I)]


class Clir(ctypes.Structure):
    _fields_ = [("sup", I), ("inv", I)]


class Llc(ctypes.Structure):
    _fields_ = [("len", U8), ("compat", U8 * 16)]


class Hlc(ctypes.Structure):
    _fields_ = [("len", U8), ("compat", U8 * 3)]


class GsmMncc(ctypes.Structure):
    _fields_ = [("msg_type", U32), ("callref", U32), ("fields", U32),
                ("bearer_cap", BearerCap), ("called", Numero), ("calling", Numero), ("redirecting", Numero),
                ("connected", Numero), ("cause", Cause), ("progress", Progress), ("useruser", UserUser),
                ("facility", Facility), ("cccap", CcCap), ("ssversion", Facility), ("clir", Clir),
                ("signal", I), ("keypad", I), ("more", I), ("notify", I), ("emergency", I),
                ("imsi", ctypes.c_char * 16), ("lchan_type", U8), ("lchan_mode", U8), ("gcr", U8 * 16),
                ("sdp", ctypes.c_char * 1024), ("llc", Llc), ("hlc", Hlc)]


class GsmMnccHello(ctypes.Structure):
    _fields_ = [("msg_type", U32), ("version", U32), ("mncc_size", U32), ("data_frame_size", U32),
                ("called_offset", U32), ("signal_offset", U32), ("emergency_offset", U32),
                ("lchan_type_offset", U32)]


class SockaddrStorage(ctypes.Structure):
    _fields_ = [("ss_family", ctypes.c_uint16), ("data", U8 * 118), ("align", ctypes.c_uint64)]


class GsmMnccRtp(ctypes.Structure):
    _fields_ = [("msg_type", U32), ("callref", U32), ("addr", SockaddrStorage), ("payload_type", U32),
                ("payload_msg_type", U32), ("sdp", ctypes.c_char * 1024)]


assert ctypes.sizeof(SockaddrStorage) == 128


def nom(t):
    return NOMS.get(t, "0x%04x" % t)


def journal(fmt, *a):
    sys.stdout.write(time.strftime("%H:%M:%S ") + (fmt % a if a else fmt) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------------------------
# V.110 : RA2 (64 kbit/s <-> débit intermédiaire), trame de 80 bits, UART asynchrone (RA0)
# ---------------------------------------------------------------------------------------------
# Par débit utilisateur : (débit intermédiaire en kbit/s, répétition de chaque bit D, E1 E2 E3).
# 9600 -> TCH/F9.6 (4 trames V.110 par 20 ms), 4800 et moins -> TCH/F4.8 ou /F2.4 (2 trames par 20 ms).
V110_DEBITS = {9600: (16, 1, (0, 1, 1)), 4800: (8, 1, (0, 1, 1)), 2400: (8, 2, (1, 1, 0)),
               1200: (8, 4, (0, 1, 0)), 300: (8, 16, (1, 0, 0))}

# place des 48 bits D dans la trame de 80 bits (octets 1-4 et 6-9, bits 1 à 6 de chaque octet)
V110_D = [o * 8 + b for o in (1, 2, 3, 4, 6, 7, 8, 9) for b in range(1, 7)]
V110_S = (15, 31, 39, 55, 71, 79)     # S1 S3 S4 S6 S8 S9 (0 = circuit ON)
V110_X = (23, 63)                     # X (0 = ON)
V110_E = tuple(range(41, 48))         # E1..E7
V110_GARDE = 1.0                      # secondes de repos émises après cela, avant le premier octet
V110_STABLE = 40                      # trames (5 ms chacune a 9600) avec S et X à ON avant de lire les bits D

try:
    _trau = ctypes.CDLL("libosmotrau.so.11")
    for _f in ("osmo_csd_ra2_16k_pack", "osmo_csd_ra2_8k_pack", "osmo_csd_ra2_16k_unpack", "osmo_csd_ra2_8k_unpack"):
        getattr(_trau, _f).restype = None
except OSError:
    _trau = None


def ra2_pack(bits, ir):
    """bits du débit intermédiaire (liste de 0/1, 320 ou 160 pour 20 ms) -> 160 octets à 64 kbit/s."""
    if _trau is not None:
        out = (U8 * 160)()
        src = (U8 * len(bits))(*bits)
        (_trau.osmo_csd_ra2_16k_pack if ir == 16 else _trau.osmo_csd_ra2_8k_pack)(out, src, 160)
        return bytes(out)
    if ir == 16:      # 2 bits par octet (poids forts), le reste à 1
        return bytes((bits[2 * i] << 7) | (bits[2 * i + 1] << 6) | 0x3f for i in range(160))
    return bytes((bits[i] << 7) | 0x7f for i in range(160))


def ra2_unpack(octets, ir):
    if _trau is not None and len(octets) == 160:
        n = 320 if ir == 16 else 160
        out = (U8 * n)()
        src = (U8 * 160).from_buffer_copy(octets)
        (_trau.osmo_csd_ra2_16k_unpack if ir == 16 else _trau.osmo_csd_ra2_8k_unpack)(out, src, 160)
        return list(out)
    bits = []
    for o in octets:
        bits.append(o >> 7)
        if ir == 16:
            bits.append((o >> 6) & 1)
    return bits


def v110_trame(d48, e123, s=0, x=0):
    t = [1] * 80
    t[0:8] = [0] * 8
    for p, b in zip(V110_D, d48):
        t[p] = b
    for p in V110_S:
        t[p] = s
    for p in V110_X:
        t[p] = x
    for p, b in zip(V110_E, tuple(e123) + (1, 1, 1, 1)):
        t[p] = b
    return t


def v110_alignee(t):
    return not any(t[0:8]) and all(t[o * 8] for o in range(1, 10))


class Uart:
    """UART logiciel : octets <-> suite de bits start/data/parité/stop (repos = 1)."""

    def __init__(self, bits=8, parite="N", stops=1):
        self.bits, self.parite, self.stops = bits, parite, stops
        self.tx = []                   # bits à émettre
        self.rx_etat, self.rx_acc = 0, []
        self.bits_par_octet = 1 + bits + (parite != "N") + stops

    def ecrire(self, donnees):
        for o in donnees:
            d = [(o >> i) & 1 for i in range(self.bits)]
            t = [0] + d
            if self.parite in "OE":
                t.append((sum(d) + (self.parite == "O")) & 1)
            elif self.parite in "01":
                t.append(int(self.parite))
            self.tx += t + [1] * self.stops

    def bits_tx(self, n):
        r = self.tx[:n]
        del self.tx[:n]
        return r + [1] * (n - len(r))

    def bits_rx(self, bits):
        """avale des bits reçus, rend les octets complets."""
        sortie = bytearray()
        nb = self.bits + (self.parite != "N")
        for b in bits:
            if self.rx_etat == 0:               # repos : attend le bit de start
                if b == 0:
                    self.rx_etat, self.rx_acc = 1, []
            elif self.rx_etat == 1:
                self.rx_acc.append(b)
                if len(self.rx_acc) == nb:
                    self.rx_etat = 2
            else:                               # bit de stop
                if b == 1:
                    sortie.append(sum(v << i for i, v in enumerate(self.rx_acc[:self.bits])))
                self.rx_etat = 0
        return bytes(sortie)


# ---------------------------------------------------------------------------------------------
# Services derrière le modem
# ---------------------------------------------------------------------------------------------
class Service:
    """Ce qui répond au bout du modem. `emettre` est posé par le modem (octets vers le mobile)."""
    emettre = None
    fd = None                          # descripteur à surveiller (cmd:, tcp:), None sinon

    def ouvrir(self, appel): pass
    def recu(self, donnees): pass      # octets venus du mobile
    def lisible(self): pass            # le descripteur `fd` a des données
    def fermer(self): pass


class ServiceEcho(Service):
    def recu(self, donnees):
        self.emettre(donnees)


class ServiceAccueil(Service):
    """Une bannière, puis l'écho de ce qui est tapé (CR rendu en CR LF)."""

    def ouvrir(self, appel):
        self.emettre(("\r\nCONNECT %d\r\nosmo-mncc-csd, modem V.110 du banc\r\n"
                      "appel data de %s vers %s, %d bit/s, %d%s%d\r\n"
                      "ce que vous tapez vous revient (echo). Raccrochez pour finir.\r\n> "
                      % (appel["debit"], appel["de"], appel["vers"], appel["debit"], appel["bits"], appel["parite"],
                         appel["stops"])).encode())

    def recu(self, donnees):
        self.emettre(donnees.replace(b"\r", b"\r\n> "))


class ServiceCommande(Service):
    """cmd:LIGNE : la ligne de commande tourne sur un pty (pppd, un getty, un programme à soi)."""

    def __init__(self, ligne):
        self.ligne, self.pid = ligne, None

    def ouvrir(self, appel):
        import pty
        env = dict(os.environ, CSD_DE=appel["de"], CSD_VERS=appel["vers"], CSD_DEBIT=str(appel["debit"]))
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execvpe("/bin/sh", ["/bin/sh", "-c", self.ligne], env)

    def recu(self, donnees):
        try:
            os.write(self.fd, donnees)
        except OSError:
            pass

    def lisible(self):
        try:
            d = os.read(self.fd, 256)
        except OSError:
            d = b""
        if not d:
            return False
        self.emettre(d)
        return True

    def fermer(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        if self.pid:
            try:
                os.kill(self.pid, 15)
                os.waitpid(self.pid, os.WNOHANG)
            except OSError:
                pass


class ServiceTcp(Service):
    """tcp:HOTE:PORT : les octets de l'appel vont à une connexion TCP et en reviennent."""

    def __init__(self, cible):
        h, _, p = cible.rpartition(":")
        self.cible, self.s = (h, int(p)), None

    def ouvrir(self, appel):
        try:
            self.s = socket.create_connection(self.cible, timeout=3)
            self.s.setblocking(False)
            self.fd = self.s.fileno()
        except OSError as e:
            self.emettre(("\r\nNO CARRIER (%s)\r\n" % e).encode())

    def recu(self, donnees):
        if self.s:
            try:
                self.s.sendall(donnees)
            except OSError:
                pass

    def lisible(self):
        try:
            d = self.s.recv(256)
        except BlockingIOError:
            return True
        except OSError:
            d = b""
        if not d:
            return False
        self.emettre(d)
        return True

    def fermer(self):
        if self.s:
            self.s.close()


def fabrique_service(spec):
    if spec == "echo":
        return ServiceEcho()
    if spec == "accueil":
        return ServiceAccueil()
    if spec.startswith("cmd:"):
        return ServiceCommande(spec[4:])
    if spec.startswith("tcp:"):
        return ServiceTcp(spec[4:])
    raise ValueError("service inconnu : %s (echo, accueil, cmd:LIGNE, tcp:HOTE:PORT)" % spec)


# ---------------------------------------------------------------------------------------------
# Le modem : RTP CLEARMODE <-> V.110 <-> UART <-> service
# ---------------------------------------------------------------------------------------------
class Modem:
    def __init__(self, aig, appel, service, distant, pt):
        self.aig, self.appel, self.service, self.distant, self.pt = aig, appel, service, distant, pt
        self.ir, self.rep, self.e123 = V110_DEBITS.get(appel["debit"], V110_DEBITS[9600])
        self.uart = Uart(appel["bits"], appel["parite"], appel["stops"])
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sonde = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sonde.connect(distant)                         # l'adresse locale par laquelle on joint le MGW
        self.s.bind((sonde.getsockname()[0], 0))
        sonde.close()
        self.s.setblocking(False)
        self.local = self.s.getsockname()
        self.seq, self.ts, self.ssrc = random.randrange(65536), random.randrange(1 << 31), random.randrange(1 << 32)
        self.rx_bits, self.synchro = [], False
        self.actif, self.prochain = False, 0.0
        self.n_rx = self.n_tx = self.n_rtp_rx = self.n_rtp_tx = self.n_desync = 0
        self.porteuse = False                           # le mobile a mis S et X à ON
        self.stable = 0                                 # trames V.110 de suite avec S et X à ON
        self.emet_a = None                              # heure à partir de laquelle le modem émet
        service.emettre = self.uart.ecrire
        aig.sel.register(self.s, selectors.EVENT_READ, ("rtp", self))

    def demarrer(self):
        if self.actif:
            return
        self.actif, self.prochain = True, time.monotonic()
        self.service.ouvrir(self.appel)
        if self.service.fd is not None:
            self.aig.sel.register(self.service.fd, selectors.EVENT_READ, ("service", self))
        journal("[modem %x] en ligne : %s -> %s, %d bit/s %d%s%d, RTP %s:%d <-> MGW %s:%d (pt %d)", self.appel["ref"],
                self.appel["de"], self.appel["vers"], self.appel["debit"], self.appel["bits"], self.appel["parite"],
                self.appel["stops"], self.local[0], self.local[1], self.distant[0], self.distant[1], self.pt)

    def arreter(self):
        for f in (self.s, self.service.fd):
            if f is not None:
                try:
                    self.aig.sel.unregister(f)
                except (KeyError, ValueError):
                    pass
        self.service.fermer()
        self.s.close()
        self.actif = False
        journal("[modem %x] raccroché : %d octets reçus du mobile, %d envoyés, RTP rx %d tx %d, %d pertes de synchro",
                self.appel["ref"], self.n_rx, self.n_tx // self.uart.bits_par_octet, self.n_rtp_rx, self.n_rtp_tx, self.n_desync)

    # --- descendant : service -> mobile ---
    def tic(self, maintenant):
        """toutes les 20 ms : un paquet RTP de 160 octets."""
        while self.actif and maintenant >= self.prochain:
            self.prochain += 0.020
            if maintenant - self.prochain > 0.2:       # on a pris du retard : on ne rattrape pas en rafale
                self.prochain = maintenant
            bits = []
            for _ in range(4 if self.ir == 16 else 2):
                n = 48 // self.rep
                # Rien avant que la liaison soit posée, et une seconde de plus : le réseau finit
                # l'établissement sur FACCH, et le firmware du mobile (prim_tch.c) jette le bloc
                # data qui arrive avec un FACCH : 240 bits de moins, son UART se décale et lit
                # n'importe quoi jusqu'au prochain repos de la ligne.
                if self.emet_a is None or maintenant < self.emet_a:
                    d = [1] * n
                else:
                    self.n_tx += min(len(self.uart.tx), n)     # en bits ; en octets au raccroché
                    d = self.uart.bits_tx(n)
                if self.rep > 1:
                    d = [b for b in d for _ in range(self.rep)]
                bits += v110_trame(d, self.e123)
            charge = ra2_pack(bits, self.ir)
            ent = struct.pack("!BBHII", 0x80, self.pt, self.seq, self.ts, self.ssrc)
            self.seq, self.ts = (self.seq + 1) & 0xffff, (self.ts + 160) & 0xffffffff
            try:
                self.s.sendto(ent + charge, self.distant)
                self.n_rtp_tx += 1
            except OSError:
                pass

    # --- montant : mobile -> service ---
    def rtp_lisible(self):
        while True:
            try:
                p, _ = self.s.recvfrom(2048)
            except (BlockingIOError, OSError):
                return
            if len(p) < 12 or (p[0] >> 6) != 2:
                continue
            debut = 12 + 4 * (p[0] & 0x0f)
            if p[0] & 0x10 and len(p) >= debut + 4:    # extension d'en-tête
                debut += 4 + 4 * struct.unpack("!H", p[debut + 2:debut + 4])[0]
            charge = p[debut:]
            if len(charge) != 160:
                continue
            self.n_rtp_rx += 1
            self.rx_bits += ra2_unpack(charge, self.ir)
            self._trames()

    def _trames(self):
        b = self.rx_bits
        i = 0
        while len(b) - i >= 80:
            t = b[i:i + 80]
            if not v110_alignee(t):
                if self.synchro:
                    self.synchro = False
                    self.n_desync += 1
                i += 1
                continue
            if not self.synchro:
                self.synchro = True
                journal("[modem %x] synchro V.110 trouvée", self.appel["ref"])
            i += 80
            porteuse = not any(t[p] for p in V110_S) and not any(t[p] for p in V110_X)
            if porteuse != self.porteuse:
                self.porteuse = porteuse
                journal("[modem %x] circuits du mobile (S, X) : %s", self.appel["ref"], "ON" if porteuse else "OFF")
            d = [t[p] for p in V110_D]
            if self.rep > 1:
                d = d[::self.rep]
            # Les bits D ne valent que circuits ON, et ON depuis un moment : à l'établissement les
            # FACCH volent des bits au TCH/F9.6, les trames V.110 arrivent abîmées, S et X battent,
            # et l'UART y lirait des octets qui n'ont jamais été émis. Sinon : la ligne au repos.
            self.stable = self.stable + 1 if porteuse else 0
            if self.stable <= V110_STABLE:
                d = [1] * len(d)
            elif self.emet_a is None:
                self.emet_a = time.monotonic() + V110_GARDE
            octets = self.uart.bits_rx(d)
            if octets and self.actif:
                self.n_rx += len(octets)
                self.service.recu(octets)
        del b[:i]

    def service_lisible(self):
        if self.service.lisible() is False:            # le service a fini : on raccroche
            self.aig.raccrocher_modem(self)


# ---------------------------------------------------------------------------------------------
# L'aiguilleur
# ---------------------------------------------------------------------------------------------
class Jambe:
    def __init__(self, ref, sens, de="", vers=""):
        self.ref, self.sens, self.de, self.vers = ref, sens, de, vers
        self.pair = None               # l'autre jambe (appel entre deux mobiles)
        self.modem = None
        self.rtp = None                # (ip, port) du MGW pour cette jambe
        self.sdp = b""
        self.setup = None              # le SETUP_IND d'origine (jambe MO)
        self.etat = "debut"
        self.ne = time.time()


class Aiguilleur:
    def __init__(self, args):
        self.args = args
        self.sel = selectors.DefaultSelector()
        self.msc = None                # socket vers le MSC
        self.sip = None                # osmo-sip-connector branché chez nous
        self.hello = None              # le HELLO du MSC, redonné à chaque client
        self.jambes = {}               # callref -> Jambe (appels data seulement)
        self.ref = 0x40000000          # nos références (le MSC prend 0x80000000+, sip-connector part de 1)
        self.services = {}
        for s in args.service:
            n, _, spec = s.partition("=")
            fabrique_service(spec)     # vérifie la syntaxe dès le départ
            self.services[n] = spec
        self.ecoute = None
        self.essai_msc = 0.0

    # --- sockets ---
    def ouvrir_ecoute(self):
        try:
            os.unlink(self.args.sip)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        s.bind(self.args.sip)
        os.chmod(self.args.sip, 0o666)
        s.listen(1)
        s.setblocking(False)
        self.sel.register(s, selectors.EVENT_READ, ("ecoute", None))
        self.ecoute = s

    def brancher_msc(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            s.connect(self.args.msc)
        except OSError as e:
            s.close()
            if e.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                journal("MSC %s : %s", self.args.msc, e)
            return
        self.msc = s
        self.sel.register(s, selectors.EVENT_READ, ("msc", None))
        journal("branché au MSC (%s)", self.args.msc)

    def perdre_msc(self):
        journal("MSC perdu : %d appel(s) data abandonné(s), osmo-sip-connector débranché", len(self.jambes))
        for j in list(self.jambes.values()):
            self.oublier(j)
        self.sel.unregister(self.msc)
        self.msc.close()
        self.msc, self.hello = None, None
        self.perdre_sip()              # il se rebranchera et recevra le nouveau HELLO

    def perdre_sip(self):
        if self.sip is not None:
            self.sel.unregister(self.sip)
            self.sip.close()
            self.sip = None
            journal("osmo-sip-connector débranché")

    def accepter_sip(self):
        c, _ = self.ecoute.accept()
        if self.hello is None:         # pas de MSC : pas de HELLO à donner, qu'il réessaie
            c.close()
            return
        self.perdre_sip()
        self.sip = c
        self.sel.register(c, selectors.EVENT_READ, ("sip", None))
        c.send(self.hello)
        journal("osmo-sip-connector branché (%s)", self.args.sip)

    def vers_msc(self, msg):
        try:
            self.msc.send(bytes(msg))
        except OSError as e:
            journal("écriture MSC : %s", e)

    # --- messages vers le MSC ---
    def signal(self, t, ref, cause=None):
        m = GsmMncc(msg_type=t, callref=ref)
        if cause is not None:
            m.fields |= MNCC_F_CAUSE
            m.cause.location, m.cause.coding, m.cause.value = CAUSE_LOC_PRN_S_LU, 3, cause
        journal("  -> MSC %s (%x)%s", nom(t), ref, "" if cause is None else " cause %d" % cause)
        self.vers_msc(m)

    def rtp(self, t, ref, adresse=None, sdp=b""):
        m = GsmMnccRtp(msg_type=t, callref=ref)
        if adresse is not None:
            sa = struct.pack("=H", socket.AF_INET) + struct.pack("!H", adresse[1]) + socket.inet_aton(adresse[0])
            ctypes.memmove(ctypes.addressof(m.addr), sa, len(sa))
        m.sdp = sdp[:1023]
        journal("  -> MSC %s (%x)%s", nom(t), ref, "" if adresse is None else " %s:%d" % adresse)
        self.vers_msc(m)

    # --- données venues du MSC ---
    def du_msc(self):
        try:
            d = self.msc.recv(65536)
        except OSError:
            d = b""
        if not d:
            self.perdre_msc()
            return
        if len(d) < 8:
            return
        t, ref = struct.unpack_from("=II", d)
        if t == MNCC_SOCKET_HELLO:
            h = GsmMnccHello.from_buffer_copy(d[:ctypes.sizeof(GsmMnccHello)])
            ok = (h.version == MNCC_SOCK_VERSION and h.mncc_size == ctypes.sizeof(GsmMncc)
                  and h.called_offset == GsmMncc.called.offset and h.signal_offset == GsmMncc.signal.offset
                  and h.emergency_offset == GsmMncc.emergency.offset
                  and h.lchan_type_offset == GsmMncc.lchan_type.offset)
            journal("HELLO du MSC : version %d, gsm_mncc de %d octets%s", h.version, h.mncc_size,
                    "" if ok else "  *** PAS la structure attendue (%d octets, version %d) : les appels data seront "
                    "refusés, la voix passe ***" % (ctypes.sizeof(GsmMncc), MNCC_SOCK_VERSION))
            self.hello, self.compatible = d, ok
            return
        if t == MNCC_SETUP_IND and len(d) >= ctypes.sizeof(GsmMncc):
            m = GsmMncc.from_buffer_copy(d[:ctypes.sizeof(GsmMncc)])
            if m.fields & MNCC_F_BEARER_CAP and m.bearer_cap.transfer != BCAP_SPEECH:
                self.setup_data(m)
                return
        if ref in self.jambes:
            self.data(self.jambes[ref], t, d)
            return
        if self.sip is not None:       # voix : tel quel vers osmo-sip-connector
            try:
                self.sip.send(d)
            except OSError:
                self.perdre_sip()
        elif t == MNCC_SETUP_IND:
            journal("appel voix %x sans osmo-sip-connector : refusé", ref)
            self.signal(MNCC_REJ_REQ, ref, CAUSE_DEST_OOO)

    def du_sip(self):
        try:
            d = self.sip.recv(65536)
        except OSError:
            d = b""
        if not d:
            self.perdre_sip()
            return
        if self.msc is not None:
            try:
                self.msc.send(d)
            except OSError:
                pass

    # --- appels data ---
    def setup_data(self, m):
        de, vers = m.calling.number.decode(errors="replace"), m.called.number.decode(errors="replace")
        bc = m.bearer_cap
        journal("appel DATA %x : %s -> %s (transfert %d, %s, %s bit/s, %s, %d bits, parité %s, %d stop)", m.callref, de,
                vers, bc.transfer, "asynchrone" if bc.data.async_ else "synchrone",
                UR_DEBIT.get(bc.data.user_rate, "?"), "non transparent (RLP)" if bc.data.transp in (1, 3) else "transparent",
                bc.data.nr_data_bits, PARITE.get(bc.data.parity, "?"), bc.data.nr_stop_bits)
        if not getattr(self, "compatible", False):
            self.signal(MNCC_REJ_REQ, m.callref, CAUSE_RESOURCE_UNAVAIL)
            return
        j = Jambe(m.callref, "mo", de, vers)
        j.setup = m
        self.jambes[j.ref] = j
        if vers in self.services and (bc.data.transp in (1, 3) or not bc.data.async_):
            journal("  le modem ne fait que l'asynchrone transparent : refusé")
            self.refuser(j, CAUSE_BEARER_UNAVAIL)
            return
        j.etat = "rtp"
        self.rtp(MNCC_RTP_CREATE, j.ref)

    def data(self, j, t, d):
        journal("MSC -> %s (%x, jambe %s, %s)", nom(t), j.ref, j.sens, j.etat)
        if t in (MNCC_RTP_CREATE, MNCC_RTP_CONNECT):
            r = GsmMnccRtp.from_buffer_copy(d[:ctypes.sizeof(GsmMnccRtp)].ljust(ctypes.sizeof(GsmMnccRtp), b"\0"))
            if t == MNCC_RTP_CREATE:
                self.rtp_cree(j, r)
            return
        m = GsmMncc.from_buffer_copy(d[:ctypes.sizeof(GsmMncc)].ljust(ctypes.sizeof(GsmMncc), b"\0"))
        p = j.pair
        if t == MNCC_CALL_CONF_IND:                    # le mobile appelé a accepté : son canal
            self.rtp(MNCC_RTP_CREATE, j.ref)
        elif t == MNCC_ALERT_IND:
            if p:
                self.signal(MNCC_ALERT_REQ, p.ref)
        elif t == MNCC_SETUP_CNF:                      # l'appelé a décroché
            self.signal(MNCC_SETUP_COMPL_REQ, j.ref)
            j.etat = "en ligne"
            if p and p.rtp and j.rtp:
                self.rtp(MNCC_RTP_CONNECT, j.ref, p.rtp, p.sdp)
                self.rtp(MNCC_RTP_CONNECT, p.ref, j.rtp, j.sdp)
                self.signal(MNCC_SETUP_RSP, p.ref)
                p.etat = "connexion"
            else:
                journal("  pas d'adresse RTP des deux côtés : on raccroche")
                self.fin(j, CAUSE_RESOURCE_UNAVAIL)
        elif t == MNCC_SETUP_COMPL_IND:                # l'appelant a acquitté le CONNECT
            j.etat = "en ligne"
            if j.modem:
                j.modem.demarrer()
            elif p:
                journal("appel DATA en ligne : %s (%x) <-> %s (%x), RTP du MGW %s:%d <-> %s:%d", j.de, j.ref, j.vers,
                        p.ref, j.rtp[0], j.rtp[1], p.rtp[0], p.rtp[1])
        elif t == MNCC_DISC_IND:
            self.signal(MNCC_REL_REQ, j.ref, m.cause.value or CAUSE_NORMAL)
            self.finir_pair(j, m.cause.value or CAUSE_NORMAL)
        elif t in (MNCC_REL_IND, MNCC_REJ_IND):
            self.finir_pair(j, m.cause.value or CAUSE_NORMAL)
            self.oublier(j)
        elif t == MNCC_REL_CNF:
            self.oublier(j)
        elif t in (MNCC_START_DTMF_IND, MNCC_HOLD_IND, MNCC_RETRIEVE_IND, MNCC_MODIFY_IND):
            self.signal({MNCC_START_DTMF_IND: MNCC_START_DTMF_REJ, MNCC_HOLD_IND: MNCC_HOLD_REJ,
                         MNCC_RETRIEVE_IND: MNCC_RETRIEVE_REJ, MNCC_MODIFY_IND: MNCC_MODIFY_REJ}[t], j.ref, 79)
        elif t == MNCC_STOP_DTMF_IND:
            self.signal(MNCC_STOP_DTMF_RSP, j.ref)

    def rtp_cree(self, j, r):
        fam, = struct.unpack_from("=H", bytes(r.addr), 0)
        brut = bytes(r.addr)
        j.rtp = (socket.inet_ntoa(brut[4:8]), struct.unpack("!H", brut[2:4])[0]) if fam == socket.AF_INET else None
        j.sdp = r.sdp
        m = re.search(rb"c=IN IP4 (\S+)", j.sdp)
        mp = re.search(rb"m=audio (\d+) \S+ (\d+)", j.sdp)
        if m and mp:                                   # le SDP fait foi s'il est là
            j.rtp = (m.group(1).decode(), int(mp.group(1)))
        journal("  RTP de la jambe %x : %s, type de charge %s", j.ref, j.rtp, mp.group(2).decode() if mp else r.payload_type)
        if j.rtp is None or j.rtp[1] == 0:
            self.fin(j, CAUSE_RESOURCE_UNAVAIL)
            return
        if j.sens != "mo" or j.etat != "rtp":
            return
        # jambe appelante : le canal est là, on route
        self.signal(MNCC_CALL_PROC_REQ, j.ref)
        if j.vers in self.services:
            bc = j.setup.bearer_cap.data
            appel = {"ref": j.ref, "de": j.de, "vers": j.vers, "debit": UR_DEBIT.get(bc.user_rate, 9600),
                     "bits": bc.nr_data_bits or 8, "parite": PARITE.get(bc.parity, "N"), "stops": bc.nr_stop_bits or 1}
            pt = int(mp.group(2)) if mp else (r.payload_type or 120)
            try:
                j.modem = Modem(self, appel, fabrique_service(self.services[j.vers]), j.rtp, pt)
            except OSError as e:
                journal("  modem : %s", e)
                self.fin(j, CAUSE_RESOURCE_UNAVAIL)
                return
            ip, port = j.modem.local
            if j.sdp:
                sdp = re.sub(rb"IN IP4 \S+", b"IN IP4 " + ip.encode(), j.sdp)
                sdp = re.sub(rb"m=audio \d+", b"m=audio %d" % port, sdp)
            else:
                sdp = (b"v=0\r\no=OsmoCSD 0 0 IN IP4 %s\r\ns=GSM Call\r\nc=IN IP4 %s\r\nt=0 0\r\n"
                       b"m=audio %d RTP/AVP %d\r\na=rtpmap:%d CLEARMODE/8000\r\na=ptime:20\r\n"
                       % (ip.encode(), ip.encode(), port, pt, pt))
            self.rtp(MNCC_RTP_CONNECT, j.ref, j.modem.local, sdp)
            self.signal(MNCC_SETUP_RSP, j.ref)
            j.etat = "connexion"
            return
        # vers un abonné : un second appel, mêmes capacités, le SDP de l'appelant comme côté distant
        self.ref += 1
        b = Jambe(self.ref, "mt", j.de, j.vers)
        b.pair, j.pair = j, b
        self.jambes[b.ref] = b
        s = GsmMncc(msg_type=MNCC_SETUP_REQ, callref=b.ref)
        s.fields = MNCC_F_BEARER_CAP | MNCC_F_CALLED | (j.setup.fields & MNCC_F_CALLING)
        s.bearer_cap, s.called, s.calling = j.setup.bearer_cap, j.setup.called, j.setup.calling
        s.sdp = j.sdp
        journal("  -> MSC MNCC_SETUP_REQ (%x) vers l'abonné %s", b.ref, j.vers)
        self.vers_msc(s)
        j.etat = "appel"

    def refuser(self, j, cause):
        self.signal(MNCC_REJ_REQ, j.ref, cause)
        self.oublier(j)

    def fin(self, j, cause):
        """libère la jambe côté MSC et l'autre avec elle."""
        self.signal(MNCC_REL_REQ if j.etat in ("debut", "rtp") else MNCC_DISC_REQ, j.ref, cause)
        self.finir_pair(j, cause)

    def finir_pair(self, j, cause):
        p, j.pair = j.pair, None
        if j.modem:
            j.modem.arreter()
            j.modem = None
        if p is not None:
            p.pair = None
            self.signal(MNCC_DISC_REQ if p.etat == "en ligne" else MNCC_REL_REQ, p.ref, cause)

    def oublier(self, j):
        if j.modem:
            j.modem.arreter()
            j.modem = None
        if j.pair is not None:
            j.pair.pair = None
        if self.jambes.pop(j.ref, None) is not None:
            journal("appel DATA %x terminé (%s -> %s, %.0f s)", j.ref, j.de, j.vers, time.time() - j.ne)

    def raccrocher_modem(self, modem):
        for j in list(self.jambes.values()):
            if j.modem is modem:
                journal("[modem %x] le service a fini : on raccroche", j.ref)
                self.fin(j, CAUSE_NORMAL)

    # --- boucle ---
    def tourner(self):
        self.ouvrir_ecoute()
        journal("osmo-mncc-csd : MSC %s, osmo-sip-connector sur %s, services data : %s, RA2 %s", self.args.msc,
                self.args.sip, ", ".join("%s=%s" % kv for kv in sorted(self.services.items())) or "aucun",
                "libosmotrau" if _trau is not None else "Python")
        while True:
            maintenant = time.monotonic()
            if self.msc is None and maintenant >= self.essai_msc:
                self.essai_msc = maintenant + 1.0
                self.brancher_msc()
            modems = [j.modem for j in self.jambes.values() if j.modem and j.modem.actif]
            attente = max(0.0, min(m.prochain for m in modems) - maintenant) if modems else 1.0
            for cle, _ in self.sel.select(attente):
                quoi, obj = cle.data
                if quoi == "msc" and self.msc is not None:
                    self.du_msc()
                elif quoi == "sip" and self.sip is not None and cle.fileobj is self.sip:
                    self.du_sip()
                elif quoi == "ecoute":
                    self.accepter_sip()
                elif quoi == "rtp":
                    obj.rtp_lisible()
                elif quoi == "service" and obj.actif:
                    obj.service_lisible()
            maintenant = time.monotonic()
            for m in modems:
                m.tic(maintenant)


def main():
    p = argparse.ArgumentParser(description="Aiguilleur MNCC : la voix vers osmo-sip-connector, les appels data (CSD) ici.")
    p.add_argument("--msc", default="/tmp/msc_mncc", help="socket MNCC du MSC (« mncc external » d'osmo-msc.cfg)")
    p.add_argument("--sip", default="/tmp/msc_mncc_sip", help="socket offert à osmo-sip-connector (son « socket-path »)")
    p.add_argument("--service", action="append", default=[], metavar="NUMERO=SERVICE",
                   help="numéro de service data : echo, accueil, cmd:LIGNE, tcp:HOTE:PORT (répétable)")
    a = p.parse_args()
    if not a.service:
        a.service = ["9600=accueil", "9601=echo"]
    try:
        Aiguilleur(a).tourner()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
