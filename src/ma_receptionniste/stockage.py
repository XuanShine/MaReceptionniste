import os
import tempfile
import threading
from abc import ABC, abstractmethod
from pathlib import Path, PurePosixPath

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from ma_receptionniste.chiffrement import est_deploiement_serveur


class ErreurStockage(RuntimeError):
    """Erreur d'accès ou de configuration du stockage de fichiers."""


class StockageFichiers(ABC):
    @abstractmethod
    def lire(self, cle: str) -> bytes | None:
        """Lit le fichier identifié par ``cle``, ou renvoie ``None`` s'il n'existe pas."""

    @abstractmethod
    def ecrire(self, cle: str, contenu: bytes, *, content_type: str = "application/octet-stream") -> None:
        """Écrit le fichier identifié par ``cle``."""

    @abstractmethod
    def existe(self, cle: str) -> bool:
        """Indique si ``cle`` existe dans le stockage."""

    @abstractmethod
    def supprimer(self, cle: str) -> None:
        """Supprime ``cle`` si elle existe."""

    @abstractmethod
    def sante(self) -> bool:
        """Vérifie que le stockage est accessible."""


def _normaliser_cle(cle: str) -> str:
    propre = cle.strip().lstrip("/")
    chemin = PurePosixPath(propre)
    if not propre or "\\" in propre or chemin.is_absolute() or ".." in chemin.parts:
        raise ErreurStockage(f"Clé de stockage invalide : {cle!r}")
    return str(chemin)


class StockageS3(StockageFichiers):
    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "garage",
    ) -> None:
        self.endpoint_url = endpoint_url.strip()
        self.bucket = bucket.strip()
        self.access_key_id = access_key_id.strip()
        self.secret_access_key = secret_access_key.strip()
        self.region = (region or "garage").strip()
        self._thread_local = threading.local()

    def _client(self):
        client = getattr(self._thread_local, "client", None)
        if client is None:
            session = boto3.session.Session()
            client = session.client(
                "s3",
                endpoint_url=self.endpoint_url,
                aws_access_key_id=self.access_key_id,
                aws_secret_access_key=self.secret_access_key,
                region_name=self.region,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2},
                ),
            )
            self._thread_local.client = client
        return client

    @staticmethod
    def _est_absent(erreur: ClientError) -> bool:
        code = str(erreur.response.get("Error", {}).get("Code", ""))
        statut = erreur.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in {"NoSuchKey", "NoSuchBucket", "404", "NotFound"} or statut == 404

    def lire(self, cle: str) -> bytes | None:
        cible = _normaliser_cle(cle)
        try:
            reponse = self._client().get_object(Bucket=self.bucket, Key=cible)
            return reponse["Body"].read()
        except ClientError as erreur:
            if self._est_absent(erreur):
                return None
            raise ErreurStockage(f"Impossible de lire {cible} sur S3.") from erreur
        except BotoCoreError as erreur:
            raise ErreurStockage(f"Impossible de lire {cible} sur S3.") from erreur

    def ecrire(self, cle: str, contenu: bytes, *, content_type: str = "application/octet-stream") -> None:
        cible = _normaliser_cle(cle)
        try:
            self._client().put_object(
                Bucket=self.bucket,
                Key=cible,
                Body=contenu,
                ContentType=content_type,
            )
        except (ClientError, BotoCoreError) as erreur:
            raise ErreurStockage(f"Impossible d'écrire {cible} sur S3.") from erreur

    def existe(self, cle: str) -> bool:
        cible = _normaliser_cle(cle)
        try:
            self._client().head_object(Bucket=self.bucket, Key=cible)
            return True
        except ClientError as erreur:
            if self._est_absent(erreur):
                return False
            raise ErreurStockage(f"Impossible de vérifier {cible} sur S3.") from erreur
        except BotoCoreError as erreur:
            raise ErreurStockage(f"Impossible de vérifier {cible} sur S3.") from erreur

    def supprimer(self, cle: str) -> None:
        cible = _normaliser_cle(cle)
        try:
            self._client().delete_object(Bucket=self.bucket, Key=cible)
        except (ClientError, BotoCoreError) as erreur:
            raise ErreurStockage(f"Impossible de supprimer {cible} sur S3.") from erreur

    def sante(self) -> bool:
        try:
            self._client().head_bucket(Bucket=self.bucket)
            return True
        except Exception:
            return False


class StockageLocal(StockageFichiers):
    def __init__(self, racine: Path) -> None:
        self.racine = racine.resolve()
        self.racine.mkdir(parents=True, exist_ok=True)

    def _chemin(self, cle: str) -> Path:
        cible = (self.racine / _normaliser_cle(cle)).resolve()
        if cible != self.racine and self.racine not in cible.parents:
            raise ErreurStockage(f"Chemin hors stockage : {cle!r}")
        return cible

    def lire(self, cle: str) -> bytes | None:
        cible = self._chemin(cle)
        try:
            return cible.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as erreur:
            raise ErreurStockage(f"Impossible de lire {cle}.") from erreur

    def ecrire(self, cle: str, contenu: bytes, *, content_type: str = "application/octet-stream") -> None:
        del content_type
        cible = self._chemin(cle)
        cible.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd, chemin_tmp = tempfile.mkstemp(prefix=".tmp-", dir=cible.parent)
            try:
                with os.fdopen(fd, "wb") as flux:
                    flux.write(contenu)
                os.replace(chemin_tmp, cible)
            except Exception:
                Path(chemin_tmp).unlink(missing_ok=True)
                raise
        except OSError as erreur:
            raise ErreurStockage(f"Impossible d'écrire {cle}.") from erreur

    def existe(self, cle: str) -> bool:
        return self._chemin(cle).is_file()

    def supprimer(self, cle: str) -> None:
        try:
            self._chemin(cle).unlink(missing_ok=True)
        except OSError as erreur:
            raise ErreurStockage(f"Impossible de supprimer {cle}.") from erreur

    def sante(self) -> bool:
        return self.racine.is_dir()


_CACHE_VERROU = threading.Lock()
_S3_CACHE: tuple[tuple[str, str, str, str, str], StockageS3] | None = None


def obtenir_stockage() -> StockageFichiers:
    global _S3_CACHE
    endpoint = (os.environ.get("S3_ENDPOINT_URL") or "").strip()
    if endpoint:
        bucket = (os.environ.get("S3_BUCKET") or "").strip()
        access_key = (os.environ.get("S3_ACCESS_KEY_ID") or "").strip()
        secret_key = (os.environ.get("S3_SECRET_ACCESS_KEY") or "").strip()
        region = (os.environ.get("S3_REGION") or "garage").strip()
        if not (bucket and access_key and secret_key):
            raise ErreurStockage("Configurez S3_BUCKET, S3_ACCESS_KEY_ID et S3_SECRET_ACCESS_KEY.")
        params = (endpoint, bucket, access_key, secret_key, region)
        with _CACHE_VERROU:
            if _S3_CACHE is None or _S3_CACHE[0] != params:
                _S3_CACHE = (
                    params,
                    StockageS3(
                        endpoint_url=endpoint,
                        bucket=bucket,
                        access_key_id=access_key,
                        secret_access_key=secret_key,
                        region=region,
                    ),
                )
            return _S3_CACHE[1]

    if est_deploiement_serveur():
        raise ErreurStockage("S3_ENDPOINT_URL est obligatoire en production.")
    dossier = Path(os.environ.get("FACTURES_DIR", "data/factures"))
    return StockageLocal(dossier)
