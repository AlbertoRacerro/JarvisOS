"""Realistic requests for the retrieval test of the engineering library.

Each row: (request, ids of which at least one must be among the first 3 entries answered). Half are Italian; some ramble,
as dictated text does; some have typos. ``NOT_IN_LIBRARY`` rows must be answered with 'the library does not have it'.
"""

REQUESTS: list[tuple[str, set[str]]] = [
    ("friction factor for laminar flow in a pipe", {"darcy-laminar"}),
    ("fattore di attrito moto laminare in un tubo", {"darcy-laminar"}),
    ("colebrook equation for a rough pipe", {"colebrook"}),
    ("ho un tubo rugoso di acciaio commerciale, Re 200000, mi serve il fattore di attrito", {"colebrook", "haaland", "swamee-jain"}),
    ("explicit friction factor, haaland", {"haaland"}),
    ("swamee jain per il fattore di attrito", {"swamee-jain"}),
    ("blasius smooth pipe turbulent friction", {"blasius"}),
    ("mcadams 0.184 smooth pipe friction factor high reynolds", {"mcadams-smooth"}),
    ("prandtl von karman nikuradse smooth pipe", {"prandtl-karman-smooth"}),
    ("friction factor any regime laminar or turbulent, one formula for both", {"friction-any-regime"}),
    ("pressure drop in a straight pipe, water 0.5 L/min, 10 mm inside, 1.5 m", {"pressure-drop-straight-pipe"}),
    ("perdita di carico in un tubo rettilineo lungo 3 m con diametro 20 mm", {"pressure-drop-straight-pipe"}),
    ("allora, ho una linea con l'acqua e vorrei sapere la caduta di pressione per attrito, diciamo tubo dritto", {"pressure-drop-straight-pipe"}),
    ("numero di Reynolds in un tubo", {"reynolds"}),
    ("calcolami il numero di Reinolds, ho densita viscosita e velocita", {"reynolds"}),
    ("numero di Prandtl dell'acqua", {"prandtl"}),
    ("graetz number thermal entry", {"graetz"}),
    ("quanto e' lungo il tratto di ingresso idrodinamico in regime laminare", {"entry-length-hydrodynamic-laminar"}),
    ("thermal entry length laminar flow", {"entry-length-thermal-laminar"}),
    ("entry length for turbulent pipe flow", {"entry-length-hydrodynamic-turbulent"}),
    ("nusselt laminar fully developed constant wall temperature", {"nu-laminar-const-wall-temperature"}),
    ("nusselt laminare completamente sviluppato flusso termico costante", {"nu-laminar-const-heat-flux"}),
    ("hausen correlation short tube laminar mean nusselt", {"nu-hausen-laminar-entry"}),
    ("baehr stephan laminar entry nusselt", {"nu-baehr-stephan-laminar-entry"}),
    ("sieder tate laminar with viscosity correction", {"nu-seider-tate-laminar"}),
    ("dittus boelter heating or cooling", {"nu-dittus-boelter"}),
    ("coefficente di scambio termico, dittus boeltr", {"nu-dittus-boelter"}),
    ("gnielinski per il turbolento e la transizione", {"nu-gnielinski"}),
    ("coefficiente di scambio turbolento con correzione di viscosita alla parete, olio", {"nu-sieder-tate-turbulent"}),
    ("petukhov kirillov popov nusselt", {"nu-petukhov"}),
    ("colburn gas in tube turbulent heat transfer", {"nu-colburn"}),
    ("turbulent entry region short tube nusselt hausen", {"nu-hausen-turbulent-entry"}),
    ("from nusselt number to heat transfer coefficient h", {"h-from-nusselt"}),
    ("helical coil nusselt Xin Ebadian", {"nu-helical-xin-ebadian"}),
    ("serpentina elicoidale, perdita di carico in regime laminare", {"helical-fd-laminar-schmidt", "helical-fd-laminar-mori-nakayama"}),
    ("dean number of coiled tube", {"dean-number"}),
    ("quando il flusso in una serpentina diventa turbolento, reynolds critico", {"helical-critical-re-schmidt", "helical-critical-re-ito"}),
    ("outlet temperature of water heated in a tube with the wall at 100 C", {"tube-outlet-temperature-isothermal-wall"}),
    ("a che temperatura esce l'acqua dal tubo se la parete e' a 100 gradi", {"tube-outlet-temperature-isothermal-wall"}),
    ("I have a 1.5 m tube, 10 mm inside, 0.5 L/min of water, wall at 100 C, how hot is it leaving", {"tube-outlet-temperature-isothermal-wall"}),
    ("fouling resistance and overall heat transfer coefficient", {"fouled-overall-coefficient"}),
    ("resistenza di sporcamento nel tubo", {"fouled-overall-coefficient"}),
    ("frikzion factor turbolent rough pip", {"colebrook", "haaland", "swamee-jain"}),
    ("tubo liscio turbolento fattore di attrito Re 50000", {"blasius", "mcadams-smooth", "prandtl-karman-smooth"}),
    ("ok dunque, dittatura: tubo da dieci millimetri, acqua che scorre piano, laminare, voglio il coefficiente di scambio con flusso costante", {"nu-laminar-const-heat-flux"}),
]

# Inserts (written before the search rules were touched for them; first-run result is reported separately)
INSERT_REQUESTS: list[tuple[str, set[str]]] = [
    ("Nusselt number in a tube with a twisted tape, laminar", {"twisted-tape-laminar-nusselt-uwt", "twisted-tape-laminar-nusselt-uhf-local"}),
    ("pressure drop of a tube with a twisted tape insert, Re 20000", {"twisted-tape-turbulent-friction"}),
    ("perdita di carico con nastro ritorto nel tubo, flusso turbolento", {"twisted-tape-turbulent-friction"}),
    ("ho un nastro ritorto, mezzo giro ogni 3 diametri, come calcolo lo scambio termico in laminare", {"twisted-tape-laminar-nusselt-uwt", "twisted-tape-laminar-nusselt-uhf-local"}),
    ("fattore di attrito laminare con inserto a nastro ritorto Manglik", {"twisted-tape-laminar-friction"}),
    ("wire coil insert friction factor", {"wire-coil-friction-garcia"}),
    ("inserto a molla nel tubo, Nusselt", {"wire-coil-nusselt-garcia", "wire-coil-nusselt-garcia-with-wire-diameter"}),
    ("filo elicoidale dentro il tubo: perdita di carico", {"wire-coil-friction-garcia"}),
    ("coil insert heat transfer in a straight tube", {"wire-coil-nusselt-garcia", "wire-coil-nusselt-garcia-with-wire-diameter"}),
    ("spring insert pressure drop turbolento", {"wire-coil-friction-garcia"}),
    ("serpentina: Nusselt in flusso turbolento", {"nu-helical-schmidt", "nu-helical-mori-nakayama", "nu-helical-xin-ebadian"}),
    ("coiled tube friction factor turbulent", {"helical-fd-turbulent-schmidt", "helical-fd-turbulent-mori-nakayama"}),
    ("quale inserto aumenta di piu lo scambio in un tubo, nastro o molla", {"twisted-tape-laminar-nusselt-uwt", "wire-coil-nusselt-garcia"}),
    ("natural convection effect on laminar Nusselt in a horizontal tube", {"nu-laminar-mixed-convection-smooth-tube"}),
    ("convezione mista in un tubo liscio, laminare", {"nu-laminar-mixed-convection-smooth-tube"}),
    ("efficienza di un'aletta sottile", {"fin-efficiency-thin-strip"}),
    ("thin fin efficiency tanh", {"fin-efficiency-thin-strip"}),
]

NOT_IN_LIBRARY = [
    "heat of vaporisation of ethanol at 60 C",
    "perdita di carico di una valvola a sfera completamente aperta",
    "deflection of a cantilever beam",
    "what is the capital of France",
]

# Filter queries: everything that applies is shown, nothing about other subjects
EXACT_SETS: list[tuple[str, set[str]]] = [
    ("turbulent nusselt number in a tube", {"nu-dittus-boelter", "nu-gnielinski", "nu-sieder-tate-turbulent", "nu-petukhov",
                                            "nu-colburn", "nu-hausen-turbulent-entry", "h-from-nusselt"}),
    ("laminar friction factor", {"darcy-laminar", "friction-any-regime"}),
    ("helical coil turbulent nusselt", {"nu-helical-schmidt", "nu-helical-mori-nakayama", "nu-helical-xin-ebadian"}),
]
