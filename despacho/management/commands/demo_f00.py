"""make demo-f00 · Recorre la fase F00 de punta a punta con datos sintéticos e imprime ✓ o ✗ por comprobación."""
import os
import re
import shutil
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import IntegrityError, connection, transaction
from django.db.utils import DatabaseError
from django.test import Client

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, ident
from despacho.models import BitacoraDespacho, Empresa, PerfilUsuario
from despacho.respaldo import respaldar, restaurar, verificar_respaldo
from despacho.servicios import confirmar_perfil, crear_empresa, nueva_vigencia_perfil, perfil_en, revocar
from despacho.tareas import ejecutar_tarea

SNO, MIC = "SNO2001019X1", "MIC180522AB3"
PER = "2026-12"
CLAVE = "demo1234"
XML_SNO = b'<?xml version="1.0"?><cfdi:Comprobante Serie="V" Folio="001" Total="12000.00"><cfdi:Emisor Rfc="SNO2001019X1"/><cfdi:Receptor Rfc="OSA150101AB1"/></cfdi:Comprobante>'
XML_MIC = b'<?xml version="1.0"?><cfdi:Comprobante Serie="V" Folio="001" Total="5800.00"><cfdi:Emisor Rfc="MIC180522AB3"/><cfdi:Receptor Rfc="TMI100101XY2"/></cfdi:Comprobante>'
CSV_SNO = b"fecha,descripcion,cargo,abono,saldo\n2026-12-04,SPEI OPERADORA SASB,,11600.00,41600.00\n"


class Command(BaseCommand):
    help = "Demostración de F00: aislamiento, permisos, bitácora, originales, respaldo y restauración."

    def ok(self, cond, texto, detalle=""):
        self.resultados.append(bool(cond))
        marca = self.style.SUCCESS("✓") if cond else self.style.ERROR("✗")
        self.stdout.write(f"  {marca} {texto}" + (f"  · {detalle}" if detalle else ""))

    def titulo(self, t):
        self.stdout.write("\n" + self.style.MIGRATE_HEADING(t))

    def cliente(self, usuario):
        c = Client()
        c.force_login(usuario)
        return c

    def handle(self, *a, **o):
        import logging
        logging.getLogger("django.request").setLevel(logging.ERROR)  # los 403/404 son parte de la demostración
        self.resultados = []
        U = get_user_model()

        self.titulo("0 · Reinicio de los datos de demostración")
        eliminar_todas_las_estructuras()
        call_command("flush", interactive=False, verbosity=0)
        for d in (settings.ORIGINALES_DIR, settings.RESPALDOS_DIR):
            shutil.rmtree(d, ignore_errors=True)
        self.stdout.write("  Base, esquemas de empresa, roles y archivos de demo eliminados.")

        self.titulo("1 · Usuarios (F00.2)")
        usuarios = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("fiscal", False)]:
            u = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u, es_socio=socio)
            usuarios[nombre] = u
        F, CO, AN, AC, FI = (usuarios[k] for k in ("francisco", "contador", "aux_norte", "aux_cumbres", "fiscal"))
        self.stdout.write("  francisco (socio) · contador (ambas) · aux_norte (SNO) · aux_cumbres (MIC) · fiscal (SNO)")

        self.titulo("2 · Alta de dos empresas (F00.6) y migraciones por empresa (V-32)")
        sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 1, 1),
                            creada_por=F, contador=CO, auxiliares=[AN], fiscalista=FI)
        mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601",
                            vigente_desde=date(2025, 1, 1), sucursales=[("MTZ", "Matriz"), ("NTE", "Norte")],
                            creada_por=F, contador=CO, auxiliares=[AC])
        self.ok(sno.estado == "por_confirmar" and mic.estado == "por_confirmar", "Ambas empresas nacen «por confirmar»")
        r = self.cliente(AN).get(f"/e/{SNO}/")
        self.ok(r.status_code == 404, "El auxiliar no entra a una empresa por confirmar", f"HTTP {r.status_code}")
        confirmar_perfil(sno, CO)
        confirmar_perfil(mic, CO)
        self.ok(Empresa.objects.filter(estado="activa").count() == 2, "El contador confirma ambos perfiles → activas")
        self.ok(esquema_al_dia(sno) and esquema_al_dia(mic), "Esquemas de las dos empresas al día", "0001_base")

        self.titulo("3 · Originales con huella (F00.4)")
        can, cac, cco = self.cliente(AN), self.cliente(AC), self.cliente(CO)
        from django.core.files.uploadedfile import SimpleUploadedFile as Arch
        can.post(f"/e/{SNO}/{PER}/originales/", {"archivo": [Arch("V-001.xml", XML_SNO), Arch("estado_banco_dic.csv", CSV_SNO)]})
        cac.post(f"/e/{MIC}/{PER}/originales/", {"archivo": Arch("V-001.xml", XML_MIC)})
        r = can.post(f"/e/{SNO}/{PER}/originales/", {"archivo": Arch("V-001_copia.xml", XML_SNO)}, follow=True)
        self.ok("duplicado, 0 efectos" in r.content.decode(), "Mismo contenido otra vez → «duplicado, 0 efectos»")
        with contexto_empresa(sno, CO, "contador"):
            from libro.models import FuenteArchivo
            from libro.originales import verificar_original
            n_sno = FuenteArchivo.objects.count()
            h_sno = FuenteArchivo.objects.get(nombre="V-001.xml").huella
            integros = all(verificar_original(f) for f in FuenteArchivo.objects.all())
        with contexto_empresa(mic, CO, "contador"):
            h_mic = FuenteArchivo.objects.get(nombre="V-001.xml").huella
            n_mic = FuenteArchivo.objects.count()
        self.ok(n_sno == 2 and n_mic == 1, "SNO tiene 2 originales y MIC 1", f"SNO={n_sno} · MIC={n_mic}")
        self.ok(integros, "Los archivos en disco coinciden con su huella SHA-256")
        ruta = Path(settings.ORIGINALES_DIR) / sno.esquema / h_sno[:2] / h_sno
        self.ok(not os.access(ruta, os.W_OK) or (ruta.stat().st_mode & 0o222) == 0, "El original queda de sólo lectura", oct(ruta.stat().st_mode)[-3:])

        self.titulo("4 · Aislamiento entre empresas (F00.1 · V-13, V-31, V-42)")
        r1 = can.get(f"/e/{MIC}/{PER}/")
        r2 = can.get("/e/XAX010101AB1/")
        self.ok(r1.status_code == 404, "aux_norte pide la empresa MIC → «no existe»", f"HTTP {r1.status_code}")
        sin_token = lambda r: re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", r.content.decode())
        self.ok(r1.status_code == r2.status_code and sin_token(r1) == sin_token(r2),
                "Una empresa ajena y una inexistente responden exactamente igual (no se revela que existe)")
        r = can.get(f"/e/{SNO}/{PER}/buscar/", {"q": "V-001"})
        txt = r.content.decode()
        self.ok(h_sno in txt and h_mic not in txt, "Búsqueda «V-001» en SNO: sólo su factura, nunca la de MIC")
        rs = cco.get(f"/e/{SNO}/{PER}/originales/exportar.csv")
        rm = cco.get(f"/e/{MIC}/{PER}/originales/exportar.csv")
        ts, tm = rs.content.decode("utf-8-sig"), rm.content.decode("utf-8-sig")
        self.ok(SNO in rs["Content-Disposition"] and f"RFC: {SNO}" in ts and h_sno in ts and h_mic not in ts,
                "Exportación desde la pestaña SNO: RFC en nombre y contenido, sin datos de MIC", rs["Content-Disposition"].split("=")[1])
        self.ok(MIC in rm["Content-Disposition"] and h_mic in tm and h_sno not in tm, "Exportación desde la pestaña MIC: sólo MIC")
        ts_ = re.search(r"<b>(\d+)</b><span>Originales", cco.get(f"/e/{SNO}/{PER}/").content.decode())
        tm_ = re.search(r"<b>(\d+)</b><span>Originales", cco.get(f"/e/{MIC}/{PER}/").content.decode())
        self.ok(ts_ and tm_ and ts_.group(1) == "2" and tm_.group(1) == "1", "Caché con llave por RFC: SNO muestra 2 y MIC 1")
        try:
            with contexto_empresa(sno, CO, "contador"):
                with transaction.atomic():
                    with connection.cursor() as c:
                        c.execute(f"SELECT count(*) FROM {ident(mic.esquema)}.fuente_archivo")
            self.ok(False, "Con el rol de SNO, leer el esquema de MIC por SQL directo → permiso denegado")
        except DatabaseError as e:
            self.ok("permission denied" in str(e) or "permiso" in str(e), "Con el rol de SNO, leer el esquema de MIC por SQL directo → permiso denegado",
                    str(e).splitlines()[0][:60])

        self.titulo("5 · Permisos por función (F00.2)")
        r = self.cliente(FI).post(f"/e/{SNO}/{PER}/originales/", {"archivo": Arch("x.xml", b"<x/>")})
        self.ok(r.status_code == 403, "El fiscalista no puede subir originales", f"HTTP {r.status_code}")
        r = can.get(f"/e/{SNO}/{PER}/bitacora/")
        self.ok(r.status_code == 403, "El auxiliar no ve la bitácora (sólo el contador)", f"HTTP {r.status_code}")
        r = cco.get(f"/e/{SNO}/{PER}/bitacora/")
        self.ok(r.status_code == 200 and "Cadena íntegra" in r.content.decode(), "El contador ve la bitácora y la cadena íntegra")
        r = can.get(f"/e/{SNO}/2031-01/")
        self.ok(r.status_code == 404, "Periodo inexistente en la ruta → «no existe»")

        self.titulo("6 · Perfil con vigencias (M01)")
        with contexto_empresa(sno, CO, "contador"):
            from libro.models import PerfilVigencia
            try:
                with transaction.atomic():
                    PerfilVigencia.objects.create(regimen="626", vigente_desde=date(2026, 1, 1), creado_por="contador")
                traslape = False
            except IntegrityError:
                traslape = True
            self.ok(traslape, "Dos vigencias que inician el 01/01/2026 se traslapan → rechazo")
            nueva_vigencia_perfil("626", date(2027, 1, 1), "Cambio de régimen para 2027", CO)
            r26, r27 = perfil_en(date(2026, 12, 15)).regimen, perfil_en(date(2027, 2, 1)).regimen
        self.ok(r26 == "601" and r27 == "626", "Cambio para enero 2027 conserva diciembre 2026", f"dic={r26} · feb={r27}")

        self.titulo("7 · Revocación y tareas de fondo (M32)")
        with contexto_empresa(mic, CO, "contador"):
            antes = bit.verificar()["total"]
        revocar(AC, mic, por=F)
        r = cac.get(f"/e/{MIC}/{PER}/")
        self.ok(r.status_code == 404, "aux_cumbres revocado ya no entra a MIC", f"HTTP {r.status_code}")

        def escribir(ctx):
            ctx.verificar()
            bit.registrar("TAREA_ESCRITURA", {"nota": "no debería existir"})
            return "escrito"
        res = ejecutar_tarea(MIC, AC, "tarea_demo", escribir)
        with contexto_empresa(mic, CO, "contador"):
            despues = bit.verificar()["total"]
        cancelada = BitacoraDespacho.objects.filter(evento="TAREA_CANCELADA").exists()
        self.ok(res is None and antes == despues and cancelada, "Tarea de fondo con permiso revocado: cancelada sin escribir y registrada")

        self.titulo("8 · Bitácora encadenada (F00.3 · V-15)")
        with contexto_empresa(sno, CO, "contador"):
            v = bit.verificar()
        self.ok(v["ok"], f"Cadena de SNO íntegra con {v['total']} registros", f"cabeza {v['cabeza'][:12]}…")
        try:
            with transaction.atomic():
                with connection.cursor() as c:
                    c.execute(f"UPDATE {ident(sno.esquema)}.bitacora SET evento = 'X' WHERE id = 1")
            bloqueado = False
        except DatabaseError:
            bloqueado = True
        self.ok(bloqueado, "UPDATE directo a la bitácora bloqueado por el disparador, incluso para el dueño de la base")

        self.titulo("9 · Respaldo, verificación aislada y restauración de un RFC (F00.5 · RQ-38)")
        archivo = respaldar(sno)
        self.ok(archivo.exists(), "Respaldo de SNO creado", archivo.name)
        vr = verificar_respaldo(archivo)
        self.ok(vr["ok"], "Respaldo restaurado en una base temporal aislada y cuadrado contra su manifiesto",
                f"conteos {vr['conteos']['fuente_archivo']} originales · {vr['bitacora']['total']} eventos")
        with connection.cursor() as c:
            cab_mic = bit.verificar_cadena(c, f"{ident(mic.esquema)}.bitacora")["cabeza"]
            c.execute(f"ALTER TABLE {ident(sno.esquema)}.bitacora DISABLE TRIGGER bitacora_sin_cambios")
            c.execute(f"UPDATE {ident(sno.esquema)}.bitacora SET detalle = detalle || '{{\"alterado\": true}}'::jsonb WHERE id = 3")
            c.execute(f"ALTER TABLE {ident(sno.esquema)}.bitacora ENABLE TRIGGER bitacora_sin_cambios")
        with contexto_empresa(sno, CO, "contador"):
            v = bit.verificar()
        self.ok(not v["ok"] and v["roto_en"] == 3, "Alteración simulada (desactivando el disparador) detectada en el registro exacto",
                f"rota en #{v['roto_en']}")
        os.chmod(ruta, 0o644)
        ruta.unlink()
        self.ok(not ruta.exists(), "Simulación de pérdida: se borra del disco el original V-001.xml de SNO")
        r = restaurar(archivo, usuario="francisco")
        with contexto_empresa(sno, CO, "contador"):
            v = bit.verificar()
            integros = all(verificar_original(f) for f in FuenteArchivo.objects.all())
        self.ok(v["ok"] and integros and ruta.exists(), "Restauración: cadena íntegra, originales repuestos y verificados",
                f"esquema anterior conservado como {r['esquema_previo']}")
        with connection.cursor() as c:
            cab_mic2 = bit.verificar_cadena(c, f"{ident(mic.esquema)}.bitacora")["cabeza"]
        self.ok(cab_mic == cab_mic2, "MIC no cambió durante la restauración de SNO")
        r = can.get(f"/e/{SNO}/{PER}/originales/")
        self.ok(r.status_code == 200 and h_sno[:16] in r.content.decode(), "aux_norte vuelve a trabajar en SNO con sus permisos")

        self.titulo("10 · Bitácora del despacho")
        with connection.cursor() as c:
            vd = bit.verificar_cadena(c, bit.TABLA_DESPACHO)
        denegados = BitacoraDespacho.objects.filter(evento="ACCESO_DENEGADO").count()
        self.ok(vd["ok"], f"Cadena del despacho íntegra ({vd['total']} registros)", f"{denegados} accesos denegados registrados")

        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F00 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write(f"\nPara probarlo en el navegador: make run → http://127.0.0.1:8000  (contraseña de todos: {CLAVE})")
        self.stdout.write("  francisco · socio      contador · ambas empresas      aux_norte · sólo SNO      fiscal · SNO sin subir")
        if total != buenos:
            raise SystemExit(1)
