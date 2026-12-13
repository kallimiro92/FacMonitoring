#!/usr/bin/env python3
"""
FacMonitoring v1.0 - Automatischer Savegame-Watcher & Live-Telemetrie-Server
------------------------------------------------------------------------------------------
Funktionen:
1. Synchrones, zuverlässiges Savegame-Laden ab dem 1. Klick (liefert Daten direkt in /api/load-save).
2. Exakte Erkennung aller gebauten Maschinen (auch ohne Rezept -> "Kein Rezept"), Miner (Mk.1/2/3,
   Standort, Takt %, Energiefragmente, Ressource), Festplatten (Drop Pods), Strom-Kapazität,
   aktueller Verbrauch vs. Maximalverbrauch.
3. Getrennte Logistik: Züge (inkl. Waggon-Fracht, Stromverbrauch, Routen & Fahrzeit-Schätzung),
   Drohnen (eigener Bereich mit Flugzeit & Strom) und LKW/Traktoren (eigener Bereich).
4. Cloud / Dimensionsdepot (Mercer-Container): Zeigt alle gebauten Uploader, Standort, Material
   und ob Nachschub vorhanden ist oder der Uploader leer läuft.
5. Persistenter Bau-Verlauf über history_state.json.

Benötigt KEINE externen Python-Bibliotheken (nur Python 3 Standardbibliothek).
"""

import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import webbrowser
import zlib
from collections import Counter, defaultdict
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
DATA_DIR = Path(os.environ.get("FM_DATA_DIR") or str(BASE_DIR)).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"
OUTPUT_JSON = DATA_DIR / "map_data.json"
NOTES_JSON = DATA_DIR / "notes.json"
HISTORY_JSON = DATA_DIR / "history_state.json"
DEFAULT_PORT = 8080
IS_SERVER_MODE = False

RESCAN_EVENT = threading.Event()
CFG_LOCK = threading.Lock()
SCAN_LOCK = threading.Lock()
CURRENT_CFG = {}
ACTIVE_SAVE_PATH = ""

STANDARD_PATHS = [
    os.path.expandvars(r"%LOCALAPPDATA%\FactoryGame\Saved\SaveGames"),
    os.path.expandvars(r"%LOCALAPPDATA%\FactoryGame\Saved\SaveGames\server"),
    os.path.expandvars(r"%USERPROFILE%\AppData\Local\FactoryGame\Saved\SaveGames"),
    os.path.expanduser("~/.config/Epic/FactoryGame/Saved/SaveGames/server"),
    os.path.expanduser("~/.config/Epic/FactoryGame/Saved/SaveGames"),
]

# Basis-Stromverbrauch je Maschinentyp (MW bei 100% Takt, Satisfactory 1.0)
MACHINE_BASE_POWER_MW = {
    "Smelter": 4.0,
    "Constructor": 4.0,
    "Assembler": 15.0,
    "Foundry": 16.0,
    "Refinery": 30.0,
    "Packager": 10.0,
    "Manufacturer": 55.0,
    "Blender": 75.0,
    "Particle Accelerator": 500.0,
    "Converter": 250.0,
    "Quantum Encoder": 1000.0,
    "Miner Mk.1": 5.0,
    "Miner Mk.2": 15.0,
    "Miner Mk.3": 45.0,
    "Öl-Extraktor": 40.0,
    "Maschine": 15.0,
}

PROD_CLASS_TO_NAME = {
    b"Build_SmelterMk1_C": "Smelter",
    b"Build_ConstructorMk1_C": "Constructor",
    b"Build_AssemblerMk1_C": "Assembler",
    b"Build_FoundryMk1_C": "Foundry",
    b"Build_OilRefinery_C": "Refinery",
    b"Build_ManufacturerMk1_C": "Manufacturer",
    b"Build_Blender_C": "Blender",
    b"Build_Packager_C": "Packager",
    b"Build_HadronCollider_C": "Particle Accelerator",
    b"Build_Converter_C": "Converter",
    b"Build_QuantumEncoder_C": "Quantum Encoder",
}

FLUID_MACHINES = {"Refinery", "Blender", "Packager"}

FLUID_ITEM_NAMES = {
    "Wasser",
    "Rohöl",
    "Schweröl-Rückstand",
    "Treibstoff",
    "Rest-Treibstoff",
    "Verdünnter Treibstoff",
    "Turbo-Treibstoff",
    "Turbo-Mischtreibstoff",
    "Raketentreibstoff",
    "Nitro-Raketentreibstoff",
    "Ionisierter Treibstoff",
    "Stickstoffgas",
    "Schwefelsäure",
    "Aluminiumoxidlösung",
    "Schlamm-Aluminiumoxid",
    "Salpetersäure",
}

# Exakte Port-Anforderungen pro Rezept: (min_belt_in, min_pipe_in, min_belt_out, min_pipe_out)
# Besonders wichtig für Raffinerien & Blender (Wasser-/Öl-Rohr vs. Förderband!)
RECIPE_PORT_REQUIREMENTS = {
    # Raffinerie: 1 Band + 1 Wasserrohr -> 1 Band
    "Recipe_Alternate_PureIronIngot_C": (1, 1, 1, 0),
    "Recipe_Alternate_PureCopperIngot_C": (1, 1, 1, 0),
    "Recipe_Alternate_PureCateriumIngot_C": (1, 1, 1, 0),
    "Recipe_Alternate_PureQuartzCrystal_C": (1, 1, 1, 0),
    "Recipe_Alternate_WetConcrete_C": (1, 1, 1, 0),
    "Recipe_Alternate_SteamedCopperSheet_C": (1, 1, 1, 0),
    "Recipe_Alternate_PolyesterFabric_C": (1, 1, 1, 0),
    "Recipe_Alternate_LeachedIronIngot_C": (1, 1, 1, 0),
    "Recipe_Alternate_LeachedCopperIngot_C": (1, 1, 1, 0),
    "Recipe_Alternate_LeachedCateriumIngot_C": (1, 1, 1, 0),
    # Raffinerie: Öl & Chemie
    "Recipe_Plastic_C": (0, 1, 1, 1),
    "Recipe_Rubber_C": (0, 1, 1, 1),
    "Recipe_LiquidFuel_C": (0, 1, 1, 1),
    "Recipe_ResidualFuel_C": (0, 1, 0, 1),
    "Recipe_ResidualPlastic_C": (1, 1, 1, 0),
    "Recipe_ResidualRubber_C": (1, 1, 1, 0),
    "Recipe_Alternate_HeavyOilResidue_C": (0, 1, 1, 1),
    "Recipe_Alternate_PolymerResin_C": (0, 1, 1, 1),
    "Recipe_PetroleumCoke_C": (0, 1, 1, 0),
    "Recipe_Alternate_RecycledPlastic_C": (1, 1, 1, 0),
    "Recipe_Alternate_RecycledRubber_C": (1, 1, 1, 0),
    "Recipe_SulfuricAcid_C": (1, 1, 0, 1),
    "Recipe_LiquidTurboFuel_C": (1, 1, 0, 1),
    "Recipe_Alternate_TurboHeavyFuel_C": (1, 1, 0, 1),
    # Raffinerie: Aluminium
    "Recipe_AluminaSolution_C": (1, 1, 1, 1),
    "Recipe_Alternate_SloppyAlumina_C": (1, 1, 0, 1),
    "Recipe_AluminumScrap_C": (1, 1, 1, 1),
    "Recipe_Alternate_ElectrodeAluminumScrap_C": (1, 1, 1, 1),
    # Blender: Treibstoff, Chemie & High-Tech
    "Recipe_Alternate_DilutedFuel_C": (0, 2, 0, 1),
    "Recipe_Alternate_TurboBlendFuel_C": (2, 2, 0, 1),
    "Recipe_RocketFuel_C": (0, 2, 1, 1),
    "Recipe_Alternate_RocketFuel_Nitro_C": (2, 2, 1, 1),
    "Recipe_IonizedFuel_C": (1, 1, 1, 1),
    "Recipe_NitricAcid_C": (1, 2, 0, 1),
    "Recipe_CoolingSystem_C": (2, 2, 1, 0),
    "Recipe_Alternate_CoolingDevice_C": (2, 1, 1, 0),
    "Recipe_Battery_C": (1, 2, 1, 1),
    "Recipe_ModularFrameFused_C": (2, 1, 1, 0),
    "Recipe_Alternate_HeatFusedFrame_C": (2, 1, 1, 0),
    "Recipe_EncasedUraniumCell_C": (2, 1, 1, 1),
    "Recipe_NonFissileUranium_C": (2, 2, 1, 1),
    "Recipe_BiochemicalSculptor_C": (2, 1, 1, 0),
    # Foundry (2 Bänder rein, 1 Band raus)
    "Recipe_IngotSteel_C": (2, 0, 1, 0),
    "Recipe_Alternate_IngotSteel_1_C": (2, 0, 1, 0),
    "Recipe_Alternate_IngotSteel_2_C": (2, 0, 1, 0),
    "Recipe_Alternate_IronAlloyIngot_C": (2, 0, 1, 0),
    "Recipe_Alternate_CopperAlloyIngot_C": (2, 0, 1, 0),
    "Recipe_Alternate_BasicIronIngot_C": (2, 0, 1, 0),
    "Recipe_IngotAluminum_C": (2, 0, 1, 0),
    "Recipe_Alternate_FusedWire_C": (2, 0, 1, 0),
    # Particle Accelerator / Converter / Quantum Encoder
    "Recipe_Diamonds_C": (1, 0, 1, 0),
    "Recipe_TimeCrystal_C": (1, 0, 1, 0),
    "Recipe_NuclearPasta_C": (2, 0, 1, 0),
    "Recipe_PlutoniumPellet_C": (1, 1, 1, 0),
    "Recipe_FicsiteIngot_Iron_C": (2, 0, 1, 0),
    "Recipe_FicsiteIngot_Caterium_C": (2, 0, 1, 0),
    "Recipe_FicsiteIngot_ALUM_C": (2, 0, 1, 0),
    "Recipe_DarkMatterResidue_C": (1, 0, 0, 1),
    "Recipe_ExcitedPhotonicMatter_C": (0, 0, 0, 1),
    "Recipe_DarkMatterCrystal_C": (1, 1, 1, 0),
    "Recipe_SuperpositionOscillator_C": (3, 1, 1, 1),
    "Recipe_NeuralQuantumProcessor_C": (3, 1, 1, 1),
    "Recipe_AIExpansionServer_C": (3, 1, 1, 1),
}


def get_expected_ports(rec_cls: str, mach_type: str):
    """Gibt (min_belt_in, min_pipe_in, min_belt_out, min_pipe_out) oder None für generische Prüfung zurück."""
    if rec_cls in RECIPE_PORT_REQUIREMENTS:
        return RECIPE_PORT_REQUIREMENTS[rec_cls]

    if rec_cls in RECIPE_INPUTS:
        inputs = RECIPE_INPUTS[rec_cls]
        belt_in = sum(1 for mat, _ in inputs if base_item_name(mat) not in FLUID_ITEM_NAMES)
        pipe_in = sum(1 for mat, _ in inputs if base_item_name(mat) in FLUID_ITEM_NAMES)
        if rec_cls in RECIPE_DB:
            _, _, unit, _ = RECIPE_DB[rec_cls]
            is_fluid_out = "m³" in unit
            return (belt_in, pipe_in, 0 if is_fluid_out else 1, 1 if is_fluid_out else 0)
        return (belt_in, pipe_in, 1, 0)

    if mach_type in ("Smelter", "Constructor"):
        return (1, 0, 1, 0)
    if mach_type in ("Assembler", "Foundry"):
        return (2, 0, 1, 0)
    if mach_type == "Manufacturer":
        return (3, 0, 1, 0)
    return None

# Weitere strombetriebene / angeschlossene Gebäude für den Störungsmelder:
# cls_bytes -> (Anzeigename, needs_power, is_generator, needs_in, needs_pipe)
EXTRA_POWERED_BUILDINGS = {
    b"Build_WaterPump_C": ("Wasser-Extraktor", True, False, False, True),
    b"Build_FrackingSmasher_C": ("Ressourcen-Brunnen (Druckerzeuger)", True, False, False, False),
    b"Build_FrackingExtractor_C": ("Ressourcen-Brunnen (Extraktor)", False, False, False, True),
    b"Build_PipelinePump_C": ("Pipeline-Pumpe Mk.1", True, False, False, True),
    b"Build_PipelinePumpMk2_C": ("Pipeline-Pumpe Mk.2", True, False, False, True),
    b"Build_GeneratorFuel_C": ("Treibstoff-Generator", True, True, False, True),
    b"Build_GeneratorCoal_C": ("Kohlekraftwerk", True, True, True, True),
    b"Build_GeneratorNuclear_C": ("Atomkraftwerk", True, True, True, True),
    b"Build_GeneratorGeoThermal_C": ("Geothermie-Kraftwerk", True, True, False, False),
    b"Build_GeneratorBiomass_C": ("Biomasse-Brenner", True, True, False, False),
    b"Build_GeneratorBiomass_Automated_C": ("Biomasse-Brenner", True, True, False, False),
    b"Build_GeneratorIntegratedBiomass_C": ("HUB Biomasse-Brenner", True, True, False, False),
    b"Build_AlienPowerBuilding_C": ("Alien Power Augmenter", True, True, False, False),
    b"Build_DroneStation_C": ("Drohnenhafen", True, False, False, False),
    b"Build_TruckStation_C": ("LKW-Station", True, False, False, False),
    b"Build_ResourceSink_C": ("Ressourcen-Schredder", True, False, True, False),
    b"Build_RadarTower_C": ("Radarturm", True, False, False, False),
    b"Build_PipeHyperStart_C": ("Hypertube-Eingang", True, False, False, False),
}

RECIPE_DB = {
    # Standard-Basisrezepte (Tier 0-4)
    "Recipe_IngotIron_C": ("Eisenbarren", 30.0, "/ min", "Smelter"),
    "Recipe_IngotCopper_C": ("Kupferbarren", 30.0, "/ min", "Smelter"),
    "Recipe_IngotCaterium_C": ("Cateriumbarren", 15.0, "/ min", "Smelter"),
    "Recipe_IngotSteel_C": ("Stahlbarren", 45.0, "/ min", "Foundry"),
    "Recipe_IngotAluminum_C": ("Aluminiumbarren", 60.0, "/ min", "Foundry"),
    "Recipe_IronPlate_C": ("Eisenplatten", 20.0, "/ min", "Constructor"),
    "Recipe_IronRod_C": ("Eisenstangen", 15.0, "/ min", "Constructor"),
    "Recipe_Screw_C": ("Schrauben", 40.0, "/ min", "Constructor"),
    "Recipe_IronScrew_C": ("Schrauben", 40.0, "/ min", "Constructor"),
    "Recipe_Wire_C": ("Draht", 30.0, "/ min", "Constructor"),
    "Recipe_Cable_C": ("Kabel", 30.0, "/ min", "Constructor"),
    "Recipe_Concrete_C": ("Beton", 15.0, "/ min", "Constructor"),
    "Recipe_CopperSheet_C": ("Kupferblech", 10.0, "/ min", "Constructor"),
    "Recipe_Quickwire_C": ("Turbodraht", 60.0, "/ min", "Constructor"),
    "Recipe_SteelBeam_C": ("Stahlträger", 15.0, "/ min", "Constructor"),
    "Recipe_SteelPipe_C": ("Stahlrohre", 20.0, "/ min", "Constructor"),
    "Recipe_QuartzCrystal_C": ("Quarzkristall", 22.5, "/ min", "Constructor"),
    "Recipe_Silica_C": ("Quarzsand", 37.5, "/ min", "Constructor"),
    "Recipe_Biomass_Leaves_C": ("Biomasse (Blätter)", 60.0, "/ min", "Constructor"),
    "Recipe_Biomass_Wood_C": ("Biomasse (Holz)", 300.0, "/ min", "Constructor"),
    "Recipe_Biomass_Mycelia_C": ("Biomasse (Myzel)", 150.0, "/ min", "Constructor"),
    "Recipe_Biomass_AlienProtein_C": ("Biomasse (Alien-Protein)", 100.0, "/ min", "Constructor"),
    "Recipe_Biofuel_C": ("Fester Biotreibstoff", 60.0, "/ min", "Constructor"),
    "Recipe_SolidBiofuel_C": ("Fester Biotreibstoff", 60.0, "/ min", "Constructor"),
    "Recipe_LiquidBiofuel_C": ("Flüssig-Biotreibstoff", 40.0, "m³ / min", "Refinery"),
    "Recipe_PackagedBiofuel_C": ("Verpackter Biotreibstoff", 40.0, "/ min", "Packager"),
    "Recipe_Protein_Hog_C": ("Alien-Protein", 20.0, "/ min", "Constructor"),
    "Recipe_Protein_Spitter_C": ("Alien-Protein", 20.0, "/ min", "Constructor"),
    "Recipe_Protein_Stinger_C": ("Alien-Protein", 20.0, "/ min", "Constructor"),
    "Recipe_Protein_Crab_C": ("Alien-Protein", 20.0, "/ min", "Constructor"),
    "Recipe_IronPlateReinforced_C": ("Verstärkte Eisenplatten", 5.0, "/ min", "Assembler"),
    "Recipe_ReinforcedIronPlate_C": ("Verstärkte Eisenplatten", 5.0, "/ min", "Assembler"),
    "Recipe_Rotor_C": ("Rotor", 4.0, "/ min", "Assembler"),
    "Recipe_Stator_C": ("Stator", 5.0, "/ min", "Assembler"),
    "Recipe_Motor_C": ("Motor", 5.0, "/ min", "Assembler"),
    "Recipe_ModularFrame_C": ("Modulare Rahmen", 2.0, "/ min", "Assembler"),
    "Recipe_EncasedIndustrialBeam_C": ("Stahlbetonträger", 6.0, "/ min", "Assembler"),
    "Recipe_CircuitBoard_C": ("Platinen", 7.5, "/ min", "Assembler"),
    "Recipe_AILimiter_C": ("KI-Begrenzer", 5.0, "/ min", "Assembler"),
    "Recipe_SpaceElevatorPart_1_C": ("Intelligente Beschichtung", 2.0, "/ min", "Assembler"),
    "Recipe_SpaceElevatorPart_2_C": ("Mehrzweckgerüst", 2.5, "/ min", "Assembler"),
    "Recipe_SpaceElevatorPart_3_C": ("Automatisierte Verkabelung", 2.5, "/ min", "Assembler"),
    # Öl, Chemie, Alu & High-Tech
    "Recipe_Plastic_C": ("Kunststoff", 20.0, "/ min", "Refinery"),
    "Recipe_Rubber_C": ("Gummi", 20.0, "/ min", "Refinery"),
    "Recipe_LiquidFuel_C": ("Treibstoff", 40.0, "m³ / min", "Refinery"),
    "Recipe_ResidualFuel_C": ("Rest-Treibstoff", 40.0, "m³ / min", "Refinery"),
    "Recipe_ResidualPlastic_C": ("Kunststoff (Rest)", 20.0, "/ min", "Refinery"),
    "Recipe_ResidualRubber_C": ("Gummi (Rest)", 20.0, "/ min", "Refinery"),
    "Recipe_AluminaSolution_C": ("Aluminiumoxidlösung", 120.0, "m³ / min", "Refinery"),
    "Recipe_AluminumScrap_C": ("Aluminiumschrott", 360.0, "/ min", "Refinery"),
    "Recipe_AluminumSheet_C": ("Alclad-Aluminiumblech", 30.0, "/ min", "Assembler"),
    "Recipe_AluminumCasing_C": ("Aluminiumgehäuse", 60.0, "/ min", "Constructor"),
    "Recipe_Computer_C": ("Computer", 2.5, "/ min", "Manufacturer"),
    "Recipe_ModularFrameHeavy_C": ("Schwere Modulare Rahmen", 2.0, "/ min", "Manufacturer"),
    "Recipe_HighSpeedConnector_C": ("High-Speed-Anschluss", 3.75, "/ min", "Manufacturer"),
    "Recipe_ComputerSuper_C": ("Supercomputer", 1.875, "/ min", "Manufacturer"),
    "Recipe_RadioControlUnit_C": ("Funksteuereinheit", 2.5, "/ min", "Manufacturer"),
    "Recipe_CoolingSystem_C": ("Kühlsystem", 6.0, "/ min", "Blender"),
    "Recipe_Battery_C": ("Batterie", 20.0, "/ min", "Blender"),
    "Recipe_SpaceElevatorPart_5_C": ("Modulare Antriebseinheit", 2.5, "/ min", "Manufacturer"),
    "Recipe_SpaceElevatorPart_4_C": ("Vielseitiges Gerüst", 5.0, "/ min", "Manufacturer"),
    "Recipe_SpaceElevatorPart_6_C": ("Magnetfeldgenerator", 1.0, "/ min", "Assembler"),
    "Recipe_SpaceElevatorPart_7_C": ("Montage-Leitsystem", 0.75, "/ min", "Assembler"),
    "Recipe_SpaceElevatorPart_8_C": ("Thermische Antriebsrakete", 1.0, "/ min", "Manufacturer"),
    "Recipe_SpaceElevatorPart_9_C": ("Nuklear-Pasta", 0.5, "/ min", "Particle Accelerator"),
    "Recipe_SpaceElevatorPart_10_C": ("Biochemischer Bildhauer", 2.0, "/ min", "Blender"),
    "Recipe_SpaceElevatorPart_11_C": ("Ballistischer Warp-Antrieb", 1.0, "/ min", "Manufacturer"),
    "Recipe_SpaceElevatorPart_12_C": ("KI-Erweiterungsserver", 4.0, "/ min", "Quantum Encoder"),
    "Recipe_PetroleumCoke_C": ("Petrolkoks", 120.0, "/ min", "Refinery"),
    "Recipe_SulfuricAcid_C": ("Schwefelsäure", 50.0, "m³ / min", "Refinery"),
    "Recipe_NitricAcid_C": ("Salpetersäure", 30.0, "m³ / min", "Blender"),
    "Recipe_LiquidTurboFuel_C": ("Turbo-Treibstoff", 18.75, "m³ / min", "Refinery"),
    "Recipe_RocketFuel_C": ("Raketentreibstoff", 100.0, "m³ / min", "Blender"),
    "Recipe_IonizedFuel_C": ("Ionisierter Treibstoff", 40.0, "m³ / min", "Refinery"),
    "Recipe_HeatSink_C": ("Kühlkörper", 7.5, "/ min", "Assembler"),
    "Recipe_CrystalOscillator_C": ("Quarzoszillator", 1.0, "/ min", "Manufacturer"),
    "Recipe_ModularFrameFused_C": ("Verschmolzener modularer Rahmen", 1.5, "/ min", "Blender"),
    "Recipe_MotorLightweight_C": ("Turbomotor", 1.875, "/ min", "Manufacturer"),
    "Recipe_PressureConversionCube_C": ("Druckumwandlungswürfel", 1.0, "/ min", "Assembler"),
    "Recipe_ElectromagneticControlRod_C": ("Elektromagnetischer Steuerstab", 4.0, "/ min", "Assembler"),
    "Recipe_EncasedUraniumCell_C": ("Ummantelte Uranzelle", 25.0, "/ min", "Blender"),
    "Recipe_UraniumFuelRod_C": ("Uran-Brennstab", 0.4, "/ min", "Manufacturer"),
    "Recipe_CompactedCoal_C": ("Verdichtete Kohle", 25.0, "/ min", "Assembler"),
    "Recipe_BlackPowder_C": ("Schwarzpulver", 30.0, "/ min", "Assembler"),
    "Recipe_SmokelessPowder_C": ("Rauchfreies Pulver", 20.0, "/ min", "Refinery"),
    "Recipe_SAMFluctuator_C": ("SAM-Fluktuator", 10.0, "/ min", "Manufacturer"),
    "Recipe_ReanimatedSAM_C": ("Reanimiertes SAM", 30.0, "/ min", "Constructor"),
    "Recipe_FicsiteIngot_Iron_C": ("Ficsite-Barren", 10.0, "/ min", "Converter"),
    "Recipe_FicsiteIngot_Caterium_C": ("Ficsite-Barren", 15.0, "/ min", "Converter"),
    "Recipe_FicsiteIngot_ALUM_C": ("Ficsite-Barren", 30.0, "/ min", "Converter"),
    "Recipe_TimeCrystal_C": ("Zeitkristall", 6.0, "/ min", "Converter"),
    "Recipe_FicsiteMesh_C": ("Ficsite-Trigon", 30.0, "/ min", "Constructor"),
    "Recipe_Diamonds_C": ("Diamanten", 30.0, "/ min", "Particle Accelerator"),
    "Recipe_DarkMatterResidue_C": ("Dunkle-Materie-Rückstand", 100.0, "m³ / min", "Converter"),
    "Recipe_DarkMatterCrystal_C": ("Dunkle-Materie-Kristall", 30.0, "/ min", "Particle Accelerator"),
    "Recipe_SuperpositionOscillator_C": ("Superpositions-Oszillator", 5.0, "/ min", "Quantum Encoder"),
    "Recipe_NeuralQuantumProcessor_C": ("Neural-Quantenprozessor", 3.0, "/ min", "Quantum Encoder"),
    "Recipe_SingularityCell_C": ("Singularitätszelle", 10.0, "/ min", "Manufacturer"),
    # Alternativ-Rezepte
    "Recipe_Alternate_PureIronIngot_C": ("Eisenbarren (Rein)", 65.0, "/ min", "Refinery"),
    "Recipe_Alternate_PureCopperIngot_C": ("Kupferbarren (Rein)", 37.5, "/ min", "Refinery"),
    "Recipe_Alternate_PureCateriumIngot_C": ("Cateriumbarren (Rein)", 12.0, "/ min", "Refinery"),
    "Recipe_Alternate_PureQuartzCrystal_C": ("Quarzkristall (Rein)", 52.5, "/ min", "Refinery"),
    "Recipe_Alternate_PureAluminumIngot_C": ("Aluminiumbarren (Rein)", 30.0, "/ min", "Smelter"),
    "Recipe_Alternate_IronAlloyIngot_C": ("Eisenbarren (Legierung)", 75.0, "/ min", "Foundry"),
    "Recipe_Alternate_CopperAlloyIngot_C": ("Kupferbarren (Legierung)", 100.0, "/ min", "Foundry"),
    "Recipe_Alternate_SteamedCopperSheet_C": ("Kupferblech (Alt.)", 22.5, "/ min", "Refinery"),
    "Recipe_Alternate_HeavyOilResidue_C": ("Schweröl-Rückstand", 40.0, "m³ / min", "Refinery"),
    "Recipe_Alternate_PolymerResin_C": ("Polymerharz (Alt.)", 130.0, "/ min", "Refinery"),
    "Recipe_Alternate_RecycledPlastic_C": ("Kunststoff (Recycelt)", 60.0, "/ min", "Refinery"),
    "Recipe_Alternate_RecycledRubber_C": ("Gummi (Recycelt)", 60.0, "/ min", "Refinery"),
    "Recipe_Alternate_TurboBlendFuel_C": ("Turbo-Mischtreibstoff", 45.0, "m³ / min", "Blender"),
    "Recipe_Alternate_DilutedFuel_C": ("Verdünnter Treibstoff", 100.0, "m³ / min", "Blender"),
    "Recipe_Alternate_RocketFuel_Nitro_C": ("Nitro-Raketentreibstoff", 150.0, "m³ / min", "Blender"),
    "Recipe_Alternate_Rotor_C": ("Rotor (Alt.)", 11.25, "/ min", "Assembler"),
    "Recipe_Alternate_Stator_C": ("Stator (Alt.)", 8.0, "/ min", "Assembler"),
    "Recipe_Alternate_WetConcrete_C": ("Beton (Nass)", 80.0, "/ min", "Refinery"),
    "Recipe_Alternate_CircuitBoard_1_C": ("Platinen (Alt.)", 8.75, "/ min", "Assembler"),
    "Recipe_Alternate_CircuitBoard_2_C": ("Platinen (Alt.)", 12.5, "/ min", "Assembler"),
    "Recipe_Alternate_SteelRod_C": ("Stahlstangen", 48.0, "/ min", "Constructor"),
    "Recipe_Alternate_SteelPipe_Iron_C": ("Stahlrohre (Eisen-Alt.)", 25.0, "/ min", "Constructor"),
    "Recipe_Alternate_IngotSteel_1_C": ("Fester Stahlbarren (Alt.)", 60.0, "/ min", "Foundry"),
    "Recipe_Alternate_IngotSteel_2_C": ("Stahlbarren (Alt.)", 100.0, "/ min", "Foundry"),
    "Recipe_Alternate_Screw_C": ("Gegossene Schrauben (Alt.)", 50.0, "/ min", "Constructor"),
    "Recipe_Alternate_Screw_2_C": ("Stahlschrauben (Alt.)", 260.0, "/ min", "Constructor"),
    "Recipe_Alternate_Wire_1_C": ("Draht (Alt.)", 22.5, "/ min", "Constructor"),
    "Recipe_Alternate_Wire_2_C": ("Draht (Caterium-Alt.)", 120.0, "/ min", "Constructor"),
    "Recipe_Alternate_FusedWire_C": ("Draht (Verschmolzen)", 90.0, "/ min", "Assembler"),
    "Recipe_Alternate_Cable_1_C": ("Kabel (Alt.)", 100.0, "/ min", "Assembler"),
    "Recipe_Alternate_ReinforcedIronPlate_1_C": ("Verstärkte Eisenplatten (Alt.)", 15.0, "/ min", "Assembler"),
    "Recipe_Alternate_ReinforcedIronPlate_2_C": ("Verstärkte Eisenplatten (Alt.)", 5.625, "/ min", "Assembler"),
    "Recipe_Alternate_ModularFrame_C": ("Modulare Rahmen (Alt.)", 5.0, "/ min", "Assembler"),
    "Recipe_Alternate_ModularFrameHeavy_C": ("Schwere Modulare Rahmen (Alt.)", 2.8125, "/ min", "Manufacturer"),
    "Recipe_Alternate_EncasedIndustrialBeam_C": ("Stahlbetonträger (Alt.)", 4.0, "/ min", "Assembler"),
    "Recipe_Alternate_Computer_1_C": ("Computer (Alt.)", 3.75, "/ min", "Assembler"),
    "Recipe_Alternate_Computer_2_C": ("Computer (Alt.)", 2.8125, "/ min", "Manufacturer"),
    "Recipe_Alternate_SloppyAlumina_C": ("Schlamm-Aluminiumoxid (Alt.)", 240.0, "m³ / min", "Refinery"),
    "Recipe_Alternate_ElectrodeAluminumScrap_C": ("Aluminiumschrott (Alt.)", 300.0, "/ min", "Refinery"),
    "Recipe_Alternate_HeatSink_1_C": ("Kühlkörper (Alt.)", 10.0, "/ min", "Assembler"),
    "Recipe_Alternate_AILimiter_Plastic_C": ("KI-Begrenzer (Alt.)", 8.0, "/ min", "Assembler"),
    "Recipe_Alternate_HighSpeedConnector_C": ("High-Speed-Anschluss (Alt.)", 3.0, "/ min", "Manufacturer"),
}


# Exakte Rezept-Inputs (Basis-Verbrauch / min bei 100% Takt, Satisfactory 1.0/1.1)
# Schlüssel = RecipeClass, Wert = Liste aus (Basis-Materialname, Rate/min)
RECIPE_INPUTS = {
    # Eisen-Kette
    "Recipe_IronPlate_C": [("Eisenbarren", 30.0)],
    "Recipe_IronRod_C": [("Eisenbarren", 15.0)],
    "Recipe_Screw_C": [("Eisenstangen", 10.0)],
    "Recipe_IronScrew_C": [("Eisenstangen", 10.0)],
    "Recipe_Alternate_Screw_C": [("Eisenbarren", 12.5)],
    "Recipe_Alternate_Wire_1_C": [("Eisenbarren", 12.5)],
    "Recipe_IronPlateReinforced_C": [("Eisenplatten", 30.0), ("Schrauben", 60.0)],
    "Recipe_ReinforcedIronPlate_C": [("Eisenplatten", 30.0), ("Schrauben", 60.0)],
    "Recipe_Alternate_ReinforcedIronPlate_2_C": [("Eisenplatten", 18.75), ("Draht", 37.5)],
    "Recipe_Rotor_C": [("Eisenstangen", 20.0), ("Schrauben", 100.0)],
    "Recipe_Alternate_Rotor_C": [("Kupferblech", 22.5), ("Schrauben", 195.0)],
    "Recipe_ModularFrame_C": [("Verstärkte Eisenplatten", 3.0), ("Eisenstangen", 12.0)],
    "Recipe_SpaceElevatorPart_1_C": [("Verstärkte Eisenplatten", 2.0), ("Rotor", 2.0)],
    # Kupfer & Caterium
    "Recipe_Wire_C": [("Kupferbarren", 15.0)],
    "Recipe_Alternate_Wire_2_C": [("Cateriumbarren", 15.0)],
    "Recipe_CopperSheet_C": [("Kupferbarren", 20.0)],
    "Recipe_Cable_C": [("Draht", 60.0)],
    "Recipe_Alternate_Cable_1_C": [("Draht", 37.5), ("Gummi", 15.0)],
    "Recipe_Quickwire_C": [("Cateriumbarren", 12.0)],
    "Recipe_AILimiter_C": [("Kupferblech", 25.0), ("Turbodraht", 100.0)],
    "Recipe_Alternate_AILimiter_Plastic_C": [("Kunststoff", 28.0), ("Turbodraht", 120.0)],
    # Stahl
    "Recipe_Alternate_IngotSteel_1_C": [("Eisenbarren", 40.0)],
    "Recipe_SteelBeam_C": [("Stahlbarren", 60.0)],
    "Recipe_SteelPipe_C": [("Stahlbarren", 30.0)],
    "Recipe_Alternate_SteelPipe_Iron_C": [("Eisenbarren", 100.0)],
    "Recipe_Alternate_SteelRod_C": [("Stahlbarren", 12.0)],
    "Recipe_EncasedIndustrialBeam_C": [("Stahlträger", 18.0), ("Beton", 36.0)],
    "Recipe_Stator_C": [("Stahlrohre", 15.0), ("Draht", 40.0)],
    "Recipe_Alternate_Stator_C": [("Stahlrohre", 16.0), ("Turbodraht", 60.0)],
    "Recipe_Motor_C": [("Rotor", 10.0), ("Stator", 10.0)],
    "Recipe_SpaceElevatorPart_2_C": [("Modulare Rahmen", 2.5), ("Stahlträger", 30.0)],
    "Recipe_SpaceElevatorPart_3_C": [("Stator", 2.5), ("Kabel", 50.0)],
    "Recipe_ModularFrameHeavy_C": [("Modulare Rahmen", 10.0), ("Stahlrohre", 40.0), ("Stahlbetonträger", 10.0), ("Schrauben", 240.0)],
    "Recipe_Alternate_ModularFrameHeavy_C": [("Modulare Rahmen", 7.5), ("Stahlbetonträger", 9.375), ("Stahlrohre", 33.75), ("Beton", 20.625)],
    # Öl, Chemie & Treibstoff
    "Recipe_ResidualFuel_C": [("Schweröl-Rückstand", 60.0)],
    "Recipe_ResidualPlastic_C": [("Polymerharz", 60.0)],
    "Recipe_ResidualRubber_C": [("Polymerharz", 40.0)],
    "Recipe_Alternate_DilutedFuel_C": [("Schweröl-Rückstand", 50.0)],
    "Recipe_Alternate_TurboBlendFuel_C": [("Treibstoff", 15.0), ("Schweröl-Rückstand", 30.0)],
    "Recipe_Alternate_RocketFuel_Nitro_C": [("Treibstoff", 100.0)],
    # Elektronik & High-Tech
    "Recipe_CircuitBoard_C": [("Kupferblech", 15.0), ("Kunststoff", 30.0)],
    "Recipe_Alternate_CircuitBoard_1_C": [("Kunststoff", 12.5), ("Turbodraht", 37.5)],
    "Recipe_HighSpeedConnector_C": [("Turbodraht", 210.0), ("Kabel", 37.5), ("Platinen", 3.75)],
    "Recipe_Alternate_HighSpeedConnector_C": [("Turbodraht", 90.0), ("Quarzsand", 37.5), ("Platinen", 3.0)],
    "Recipe_Computer_C": [("Platinen", 10.0), ("Kabel", 20.0), ("Kunststoff", 40.0)],
    "Recipe_ComputerSuper_C": [("Computer", 7.5), ("KI-Begrenzer", 3.75), ("High-Speed-Anschluss", 5.625), ("Kunststoff", 52.5)],
    "Recipe_RadioControlUnit_C": [("Aluminiumgehäuse", 40.0), ("Quarzoszillator", 1.25), ("Computer", 2.5)],
    # Aluminium & Endgame
    "Recipe_AluminumScrap_C": [("Aluminiumoxidlösung", 240.0)],
    "Recipe_IngotAluminum_C": [("Aluminiumschrott", 90.0), ("Quarzsand", 75.0)],
    "Recipe_PureAluminumIngot_C": [("Aluminiumschrott", 60.0)],
    "Recipe_Alternate_PureAluminumIngot_C": [("Aluminiumschrott", 60.0)],
    "Recipe_AluminumSheet_C": [("Aluminiumbarren", 30.0), ("Kupferbarren", 10.0)],
    "Recipe_AluminumCasing_C": [("Aluminiumbarren", 90.0)],
    "Recipe_CoolingSystem_C": [("Kühlkörper", 12.0), ("Gummi", 12.0), ("Wasser", 30.0), ("Stickstoffgas", 150.0)],
    "Recipe_HeatSink_C": [("Alclad-Aluminiumblech", 37.5), ("Kupferblech", 22.5)],
    "Recipe_Alternate_HeatSink_1_C": [("Aluminiumgehäuse", 30.0), ("Gummi", 30.0)],
    "Recipe_CrystalOscillator_C": [("Quarzkristall", 18.0), ("Kabel", 14.0), ("Verstärkte Eisenplatten", 2.5)],
    "Recipe_ModularFrameFused_C": [("Schwere Modulare Rahmen", 1.5), ("Aluminiumgehäuse", 75.0), ("Stickstoffgas", 37.5)],
    "Recipe_MotorLightweight_C": [("Kühlsystem", 7.5), ("Funksteuereinheit", 3.75), ("Motor", 7.5), ("Gummi", 45.0)],
    "Recipe_PressureConversionCube_C": [("Verschmolzener modularer Rahmen", 1.0), ("Funksteuereinheit", 2.0)],
    "Recipe_ElectromagneticControlRod_C": [("Stator", 6.0), ("KI-Begrenzer", 4.0)],
    "Recipe_Battery_C": [("Schwefelsäure", 50.0), ("Aluminiumoxidlösung", 40.0), ("Aluminiumgehäuse", 20.0)],
    "Recipe_Alternate_Screw_2_C": [("Stahlträger", 5.0)],
    "Recipe_Alternate_EncasedIndustrialBeam_C": [("Stahlrohre", 24.0), ("Beton", 20.0)],
    "Recipe_Alternate_ModularFrame_C": [("Verstärkte Eisenplatten", 7.5), ("Schrauben", 140.0)],
    "Recipe_Alternate_RecycledPlastic_C": [("Gummi", 30.0), ("Treibstoff", 30.0)],
    "Recipe_Alternate_RecycledRubber_C": [("Kunststoff", 30.0), ("Treibstoff", 30.0)],
    "Recipe_PetroleumCoke_C": [("Schweröl-Rückstand", 40.0)],
    "Recipe_LiquidTurboFuel_C": [("Treibstoff", 22.5), ("Verdichtete Kohle", 15.0)],
    "Recipe_RocketFuel_C": [("Turbo-Treibstoff", 60.0), ("Salpetersäure", 10.0)],
    "Recipe_SpaceElevatorPart_4_C": [("Modulare Rahmen", 2.5), ("Stahlträger", 30.0)],
    "Recipe_SpaceElevatorPart_5_C": [("Motor", 2.5), ("Gummi", 15.0), ("Intelligente Beschichtung", 2.5)],
    "Recipe_SpaceElevatorPart_6_C": [("Mehrzweckgerüst", 2.5), ("Elektromagnetischer Steuerstab", 1.0)],
    "Recipe_SpaceElevatorPart_7_C": [("Automatisierte Verkabelung", 1.5), ("Supercomputer", 0.75)],
    "Recipe_SpaceElevatorPart_8_C": [("Modulare Antriebseinheit", 2.5), ("Kühlsystem", 3.0), ("Verschmolzener modularer Rahmen", 1.0), ("Turbomotor", 1.0)],
    "Recipe_SpaceElevatorPart_9_C": [("Kupferpulver", 100.0), ("Druckumwandlungswürfel", 0.5)],
    "Recipe_FicsiteIngot_Iron_C": [("Reanimiertes SAM", 40.0), ("Eisenbarren", 240.0)],
    "Recipe_FicsiteIngot_Caterium_C": [("Reanimiertes SAM", 45.0), ("Cateriumbarren", 60.0)],
    "Recipe_FicsiteIngot_ALUM_C": [("Reanimiertes SAM", 60.0), ("Aluminiumbarren", 120.0)],
    "Recipe_FicsiteMesh_C": [("Ficsite-Barren", 10.0)],
    "Recipe_TimeCrystal_C": [("Diamanten", 12.0)],
    "Recipe_DarkMatterCrystal_C": [("Diamanten", 30.0), ("Dunkle-Materie-Rückstand", 150.0)],
    "Recipe_SuperpositionOscillator_C": [("Dunkle-Materie-Kristall", 30.0), ("Quarzoszillator", 5.0), ("Alclad-Aluminiumblech", 45.0), ("Angeregte Photonenmaterie", 125.0)],
    "Recipe_NeuralQuantumProcessor_C": [("Zeitkristall", 15.0), ("Supercomputer", 3.0), ("Ficsite-Trigon", 45.0), ("Angeregte Photonenmaterie", 75.0)],
    "Recipe_SAMFluctuator_C": [("Reanimiertes SAM", 60.0), ("Draht", 50.0), ("Stahlrohre", 30.0)],
}


# Nebenprodukte (By-Products) bei 100% Takt: RecipeClass -> (Anzeigename, Rate/min, Einheit)
RECIPE_BYPRODUCTS = {
    "Recipe_Alternate_HeavyOilResidue_C": ("Polymerharz (Nebenprod.)", 20.0, "/ min"),
    "Recipe_Plastic_C": ("Schweröl-Rückstand (Nebenprod.)", 10.0, "m³ / min"),
    "Recipe_Rubber_C": ("Schweröl-Rückstand (Nebenprod.)", 20.0, "m³ / min"),
    "Recipe_LiquidFuel_C": ("Polymerharz (Nebenprod.)", 30.0, "/ min"),
    "Recipe_Alternate_PolymerResin_C": ("Schweröl-Rückstand (Nebenprod.)", 20.0, "m³ / min"),
    "Recipe_AluminaSolution_C": ("Quarzsand (Nebenprod.)", 50.0, "/ min"),
    "Recipe_AluminumScrap_C": ("Wasser (Nebenprod.)", 120.0, "m³ / min"),
    "Recipe_Alternate_ElectrodeAluminumScrap_C": ("Wasser (Nebenprod.)", 105.0, "m³ / min"),
    "Recipe_Alternate_RocketFuel_Nitro_C": ("Verdichtete Kohle (Nebenprod.)", 25.0, "/ min"),
    "Recipe_RocketFuel_C": ("Verdichtete Kohle (Nebenprod.)", 10.0, "/ min"),
    "Recipe_IonizedFuel_C": ("Verdichtete Kohle (Nebenprod.)", 5.0, "/ min"),
    "Recipe_Battery_C": ("Wasser (Nebenprod.)", 30.0, "m³ / min"),
}

# Treibstoff-Verbrauch pro Generator bei 100% Takt (Satisfactory 1.0/1.1)
FUEL_GEN_CONSUMPTION = {
    "Desc_LiquidFuel": ("Treibstoff", 20.0),
    "Desc_LiquidBiofuel": ("Flüssig-Biotreibstoff", 20.0),
    "Desc_LiquidTurboFuel": ("Turbo-Treibstoff", 7.5),
    "Desc_RocketFuel": ("Raketentreibstoff", 25.0 / 6.0),
    "Desc_IonizedFuel": ("Ionisierter Treibstoff", 3.0),
}

BASE_ITEM_ALIASES = {
    "Verdünnter Treibstoff": "Treibstoff",
    "Rest-Treibstoff": "Treibstoff",
    "Turbo-Mischtreibstoff": "Turbo-Treibstoff",
    "Nitro-Raketentreibstoff": "Raketentreibstoff",
    "Fester Stahlbarren": "Stahlbarren",
    "Gegossene Schrauben": "Schrauben",
    "Stahlschrauben": "Schrauben",
    "Biomass_ Leaves": "Biomasse",
    "Biomass_ Wood": "Biomasse",
    "Biomass_ Mycelia": "Biomasse",
    "Biomass_ Alien Protein": "Biomasse",
    "Biomasse (Blätter)": "Biomasse",
    "Biomasse (Holz)": "Biomasse",
    "Biomasse (Myzel)": "Biomasse",
    "Biomasse (Alien-Protein)": "Biomasse",
    "Biofuel": "Fester Biotreibstoff",
    "Schlamm-Aluminiumoxid": "Aluminiumoxidlösung",
}

HAND_FED_BIOMASS_RECIPES = {
    "Recipe_Biomass_Leaves_C",
    "Recipe_Biomass_Wood_C",
    "Recipe_Biomass_Mycelia_C",
    "Recipe_Biomass_AlienProtein_C",
    "Recipe_Biofuel_C",
    "Recipe_SolidBiofuel_C",
    "Recipe_Protein_Hog_C",
    "Recipe_Protein_Spitter_C",
    "Recipe_Protein_Stinger_C",
    "Recipe_Protein_Crab_C",
}


def short_actor(p: str) -> str:
    return p.split(":PersistentLevel.")[-1] if ":PersistentLevel." in p else p


def base_item_name(item_label: str) -> str:
    """Normalisiert Rezept-Varianten (z.B. 'Eisenbarren (Rein)', 'Verdünnter Treibstoff') auf das Basis-Material."""
    s = str(item_label or "").strip()
    for suffix in (" (Rein)", " (Alt.)", " (Nass)", " (Rest)", " (Nebenprod.)", " (Recycelt)", " (Legierung)", " (Eisen-Alt.)", " (Caterium-Alt.)", " (Verschmolzen)", " (Blätter)", " (Holz)", " (Myzel)", " (Alien-Protein)"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
    return BASE_ITEM_ALIASES.get(s, s)

ITEM_LABELS = {
    "Desc_OreIron_C": "Eisenerz",
    "Desc_OreCopper_C": "Kupfererz",
    "Desc_OreGold_C": "Cateriumerz",
    "Desc_OreBauxite_C": "Bauxit",
    "Desc_OreUranium_C": "Uran",
    "Desc_Stone_C": "Kalkstein",
    "Desc_Coal_C": "Kohle",
    "Desc_Sulfur_C": "Schwefel",
    "Desc_RawQuartz_C": "Rohquarz",
    "Desc_SAM_C": "SAM-Erz",
    "Desc_IronIngot_C": "Eisenbarren",
    "Desc_CopperIngot_C": "Kupferbarren",
    "Desc_SteelIngot_C": "Stahlbarren",
    "Desc_GoldIngot_C": "Cateriumbarren",
    "Desc_AluminumIngot_C": "Aluminiumbarren",
    "Desc_IronPlate_C": "Eisenplatten",
    "Desc_IronPlateReinforced_C": "Verstärkte Eisenplatten",
    "Desc_IronRod_C": "Eisenstangen",
    "Desc_IronScrew_C": "Schrauben",
    "Desc_Wire_C": "Draht",
    "Desc_Cable_C": "Kabel",
    "Desc_HighSpeedWire_C": "Turbodraht",
    "Desc_CopperSheet_C": "Kupferblech",
    "Desc_Cement_C": "Beton",
    "Desc_Silica_C": "Quarzsand",
    "Desc_QuartzCrystal_C": "Quarzkristall",
    "Desc_SteelPlate_C": "Stahlträger",
    "Desc_SteelPipe_C": "Stahlrohre",
    "Desc_SteelPlateReinforced_C": "Stahlbetonträger",
    "Desc_Plastic_C": "Kunststoff",
    "Desc_Rubber_C": "Gummi",
    "Desc_PolymerResin_C": "Polymerharz",
    "Desc_PetroleumCoke_C": "Petrolkoks",
    "Desc_AluminumScrap_C": "Aluminiumschrott",
    "Desc_AluminumPlate_C": "Alclad-Aluminiumblech",
    "Desc_AluminumCasing_C": "Aluminiumgehäuse",
    "Desc_CircuitBoard_C": "Platine",
    "Desc_CircuitBoardHighSpeed_C": "KI-Begrenzer",
    "Desc_HighSpeedConnector_C": "High-Speed-Anschluss",
    "Desc_Computer_C": "Computer",
    "Desc_ComputerSuper_C": "Supercomputer",
    "Desc_ModularFrame_C": "Modularer Rahmen",
    "Desc_ModularFrameHeavy_C": "Schwerer modularer Rahmen",
    "Desc_ModularFrameFused_C": "Verschmolzener modularer Rahmen",
    "Desc_Rotor_C": "Rotor",
    "Desc_Stator_C": "Stator",
    "Desc_Motor_C": "Motor",
    "Desc_Battery_C": "Batterie",
    "Desc_LiquidOil_C": "Rohöl",
    "Desc_Water_C": "Wasser",
    "Desc_HeavyOilResidue_C": "Schweröl-Rückstand",
    "Desc_LiquidFuel_C": "Treibstoff",
    "Desc_LiquidTurboFuel_C": "Turbo-Treibstoff",
    "Desc_RocketFuel_C": "Raketentreibstoff",
    "Desc_IonizedFuel_C": "Ionisierter Treibstoff",
    "Desc_NitrogenGas_C": "Stickstoffgas",
    "Desc_SulfuricAcid_C": "Schwefelsäure",
    "Desc_AluminaSolution_C": "Aluminiumoxidlösung",
    "Desc_NitricAcid_C": "Salpetersäure",
    "Desc_CoolingSystem_C": "Kühlsystem",
    "Desc_AluminumPlateReinforced_C": "Kühlkörper",
    "Desc_RadioControlUnit_C": "Funksteuereinheit",
    "Desc_CrystalOscillator_C": "Quarzoszillator",
    "Desc_TimeCrystal_C": "Zeitkristall",
    "Desc_Diamond_C": "Diamanten",
    "Desc_FicsiteIngot_C": "Ficsite-Barren",
    "Desc_FicsiteMesh_C": "Ficsite-Trigon",
    "Desc_GenericBiomass_C": "Biomasse",
    "Desc_Biofuel_C": "Fester Biotreibstoff",
    "Desc_Leaves_C": "Blätter",
    "Desc_Wood_C": "Holz",
    "Desc_Mycelia_C": "Myzel",
    "Desc_CompactedCoal_C": "Verdichtete Kohle",
    "Desc_Gunpowder_C": "Schwarzpulver",
    "Desc_CoolingSystem_C": "Kühlsystem",
    "Desc_MotorLightweight_C": "Turbomotor",
    "Desc_AluminumPlateReinforced_C": "Kühlkörper",
    "Desc_ElectromagneticControlRod_C": "Elektromagn. Steuerstab",
    "Desc_NuclearFuelRod_C": "Uran-Brennstab",
    "Desc_PlutoniumFuelRod_C": "Plutonium-Brennstab",
    "Desc_SAMIngot_C": "Reanimiertes SAM",
    "Desc_SAMFluctuator_C": "SAM-Fluktuator",
}

# Exakte Stack-Größen pro Item in Satisfactory 1.0/1.1 (Default = 100)
ITEM_STACK_SIZES = {
    "Desc_Cement_C": 500,
    "Desc_Wire_C": 500,
    "Desc_HighSpeedWire_C": 500,
    "Desc_IronScrew_C": 500,
    "Desc_Leaves_C": 500,
    "Desc_AluminumScrap_C": 500,
    "Desc_IronPlate_C": 200,
    "Desc_IronRod_C": 200,
    "Desc_CopperSheet_C": 200,
    "Desc_Cable_C": 200,
    "Desc_SteelPlate_C": 200,
    "Desc_SteelPipe_C": 200,
    "Desc_Plastic_C": 200,
    "Desc_Rubber_C": 200,
    "Desc_Silica_C": 200,
    "Desc_QuartzCrystal_C": 200,
    "Desc_GenericBiomass_C": 200,
    "Desc_Biofuel_C": 200,
    "Desc_Wood_C": 200,
    "Desc_Mycelia_C": 200,
    "Desc_PolymerResin_C": 200,
    "Desc_PetroleumCoke_C": 200,
    "Desc_AluminumPlate_C": 200,
    "Desc_AluminumCasing_C": 200,
    "Desc_CircuitBoard_C": 200,
    "Desc_TimeCrystal_C": 200,
    "Desc_Diamond_C": 200,
    "Desc_FicsiteMesh_C": 200,
    "Desc_Battery_C": 200,
    "Desc_OreIron_C": 100,
    "Desc_OreCopper_C": 100,
    "Desc_OreGold_C": 100,
    "Desc_OreBauxite_C": 100,
    "Desc_OreUranium_C": 100,
    "Desc_Stone_C": 100,
    "Desc_Coal_C": 100,
    "Desc_CompactedCoal_C": 100,
    "Desc_Sulfur_C": 100,
    "Desc_RawQuartz_C": 100,
    "Desc_SAM_C": 100,
    "Desc_IronIngot_C": 100,
    "Desc_CopperIngot_C": 100,
    "Desc_SteelIngot_C": 100,
    "Desc_GoldIngot_C": 100,
    "Desc_AluminumIngot_C": 100,
    "Desc_FicsiteIngot_C": 100,
    "Desc_SAMIngot_C": 100,
    "Desc_IronPlateReinforced_C": 100,
    "Desc_SteelPlateReinforced_C": 100,
    "Desc_Rotor_C": 100,
    "Desc_Stator_C": 100,
    "Desc_CircuitBoardHighSpeed_C": 100,
    "Desc_HighSpeedConnector_C": 100,
    "Desc_CrystalOscillator_C": 100,
    "Desc_AluminumPlateReinforced_C": 100,
    "Desc_CoolingSystem_C": 100,
    "Desc_ElectromagneticControlRod_C": 100,
    "Desc_SAMFluctuator_C": 100,
    "Desc_ModularFrame_C": 50,
    "Desc_ModularFrameHeavy_C": 50,
    "Desc_ModularFrameFused_C": 50,
    "Desc_Motor_C": 50,
    "Desc_MotorLightweight_C": 50,
    "Desc_Computer_C": 50,
    "Desc_ComputerSuper_C": 50,
    "Desc_RadioControlUnit_C": 50,
    "Desc_NuclearFuelRod_C": 50,
    "Desc_PlutoniumFuelRod_C": 50,
}

ORE_CLASS_TO_NODE_KEY = {
    "Desc_OreIron_C": "iron",
    "Desc_OreCopper_C": "copper",
    "Desc_Stone_C": "stone",
    "Desc_Coal_C": "coal",
    "Desc_OreGold_C": "caterium",
    "Desc_RawQuartz_C": "quartz",
    "Desc_Sulfur_C": "sulfur",
    "Desc_OreBauxite_C": "bauxite",
    "Desc_OreUranium_C": "uranium",
    "Desc_SAM_C": "sam",
}

WORLD_NODES_TEMPLATE = [
    {"key": "iron",      "tier": "Tier 1-2 (Basis)",         "name": "Eisen (Iron)",           "total": 127, "impure": 39, "normal": 42, "pure": 46},
    {"key": "copper",    "tier": "Tier 1-2 (Basis)",         "name": "Kupfer (Copper)",        "total": 37,  "impure": 9,  "normal": 16, "pure": 12},
    {"key": "stone",     "tier": "Tier 1-2 (Basis)",         "name": "Kalkstein (Limestone)",  "total": 85,  "impure": 30, "normal": 35, "pure": 20},
    {"key": "coal",      "tier": "Tier 3-4 (Stahl/Energie)", "name": "Kohle (Coal)",           "total": 39,  "impure": 13, "normal": 15, "pure": 11},
    {"key": "oil",       "tier": "Tier 3-4 (Stahl/Energie)", "name": "Rohöl (Crude Oil)",      "total": 30,  "impure": 8,  "normal": 14, "pure": 8},
    {"key": "caterium",  "tier": "Tier 5-6 (Öl/Logistik)",   "name": "Caterium",               "total": 19,  "impure": 4,  "normal": 6,  "pure": 9},
    {"key": "quartz",    "tier": "Tier 5-6 (Öl/Logistik)",   "name": "Rohquarz (Quartz)",      "total": 15,  "impure": 3,  "normal": 6,  "pure": 6},
    {"key": "sulfur",    "tier": "Tier 5-6 (Öl/Logistik)",   "name": "Schwefel (Sulfur)",      "total": 11,  "impure": 2,  "normal": 5,  "pure": 4},
    {"key": "bauxite",   "tier": "Tier 7-8 (Alu/Chemie)",    "name": "Bauxit (Bauxite)",       "total": 16,  "impure": 2,  "normal": 6,  "pure": 8},
    {"key": "uranium",   "tier": "Tier 7-8 (Alu/Chemie)",    "name": "Uran",                   "total": 4,   "impure": 0,  "normal": 1,  "pure": 3},
    {"key": "sam",       "tier": "Endgame (Quantum)",        "name": "SAM",                    "total": 13,  "impure": 3,  "normal": 5,  "pure": 5},
    {"key": "geyser",    "tier": "Power",                    "name": "Geysire",                "total": 31,  "impure": 0,  "normal": 31, "pure": 0},
]

TOTAL_WORLD_HARD_DRIVES = 118


def pretty_item_name(cls_name: str) -> str:
    if cls_name in ITEM_LABELS:
        return ITEM_LABELS[cls_name]
    clean = cls_name.replace("Desc_", "").replace("_C", "")
    return re.sub(r"(?<!^)(?=[A-Z])", " ", clean)


def pretty_recipe_fallback(rec_cls: str, inst_key: str = ""):
    clean = rec_cls.replace("Recipe_Alternate_", "").replace("Recipe_", "").replace("_C", "")
    name = re.sub(r"(?<!^)(?=[A-Z])", " ", clean).strip()
    if "Alternate" in rec_cls:
        name += " (Alt.)"
    machine = "Maschine"
    low = inst_key.lower()
    if "smelter" in low:
        machine = "Smelter"
    elif "constructor" in low:
        machine = "Constructor"
    elif "assembler" in low:
        machine = "Assembler"
    elif "foundry" in low:
        machine = "Foundry"
    elif "refinery" in low or "oilrefinery" in low:
        machine = "Refinery"
    elif "manufacturer" in low:
        machine = "Manufacturer"
    elif "blender" in low:
        machine = "Blender"
    elif "packager" in low:
        machine = "Packager"
    elif "converter" in low:
        machine = "Converter"
    elif "hadron" in low:
        machine = "Particle Accelerator"
    return name, 10.0, "/ min", machine


def extract_fstring_from_textprop(chunk: bytes) -> str:
    for off in range(8, min(65, len(chunk) - 6)):
        slen = struct.unpack_from("<i", chunk, off)[0]
        if 1 < slen <= 80 and off + 4 + slen <= len(chunk):
            raw_s = chunk[off + 4 : off + 4 + slen]
            if raw_s.endswith(b"\x00"):
                cand = raw_s[:-1].decode("utf-8", errors="ignore").strip()
                if cand and all(32 <= ord(ch) <= 255 for ch in cand) and not cand.startswith("/Game/"):
                    return cand
        elif -80 <= slen < -1 and off + 4 + (-slen * 2) <= len(chunk):
            raw_s = chunk[off + 4 : off + 4 + (-slen * 2)]
            if raw_s.endswith(b"\x00\x00"):
                cand = raw_s[:-2].decode("utf-16-le", errors="ignore").strip()
                if cand and not cand.startswith("/Game/"):
                    return cand
    return ""


def shards_from_clock(pot: float) -> int:
    if pot <= 1.005:
        return 0
    if pot <= 1.505:
        return 1
    if pot <= 2.005:
        return 2
    return 3


def load_config():
    cfg = {
        "mode": "win_local",
        "host": "127.0.0.1",
        "port": DEFAULT_PORT,
        "savegame_folder": "",
        "session_name": "",
        "selected_save": "",
        "auto_detect_standard_paths": True,
        "poll_interval_seconds": 5,
        "output_json": "map_data.json",
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as e:
            print(f"[WARNUNG] Konnte config.json nicht lesen: {e}")

    # Umgebungsvariablen (ideal für Docker / Server) überschreiben Standardwerte
    if os.environ.get("FM_SAVEGAME_FOLDER"):
        cfg["savegame_folder"] = os.environ["FM_SAVEGAME_FOLDER"].strip()
    if os.environ.get("FM_PORT"):
        try:
            cfg["port"] = int(os.environ["FM_PORT"])
        except ValueError:
            pass
    if os.environ.get("FM_POLL_INTERVAL"):
        try:
            cfg["poll_interval_seconds"] = max(3, int(os.environ["FM_POLL_INTERVAL"]))
        except ValueError:
            pass
    if os.environ.get("FM_SESSION_NAME") is not None and os.environ.get("FM_SESSION_NAME") != "":
        cfg["session_name"] = os.environ["FM_SESSION_NAME"].strip()
    return cfg


def save_config(cfg: dict):
    with CFG_LOCK:
        CURRENT_CFG.clear()
        CURRENT_CFG.update(cfg)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)


def load_history_state() -> dict:
    if HISTORY_JSON.exists():
        try:
            data = json.loads(HISTORY_JSON.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_history_state(state: dict):
    try:
        tmp = HISTORY_JSON.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, HISTORY_JSON)
    except Exception:
        pass


def list_recent_saves(cfg: dict, limit: int = 20):
    folders = resolve_savegame_folders(cfg)
    session_low = (cfg.get("session_name") or "").lower().strip()
    active_low = (ACTIVE_SAVE_PATH or "").lower()
    found = []
    seen = set()
    for folder in folders:
        try:
            for sav in folder.rglob("*.sav"):
                if sav.is_file():
                    rp = str(sav.resolve())
                    if rp in seen:
                        continue
                    seen.add(rp)
                    st = sav.stat()
                    found.append({
                        "name": sav.name,
                        "path": rp,
                        "folder": str(sav.parent),
                        "sizeMB": round(st.st_size / (1024 * 1024), 1),
                        "modified": int(st.st_mtime * 1000),
                        "matchesSession": (not session_low) or (session_low in sav.name.lower()),
                        "isActive": rp.lower() == active_low,
                    })
        except Exception:
            continue
    found.sort(key=lambda x: x["modified"], reverse=True)
    return found[:limit], [str(f) for f in folders]


def pick_folder_native(initial_dir: str = "") -> str:
    init = os.path.expanduser(os.path.expandvars(initial_dir or ""))
    if not os.path.isdir(init):
        init = os.path.expandvars(r"%LOCALAPPDATA%\FactoryGame\Saved\SaveGames")
    if not os.path.isdir(init):
        init = str(Path.home())

    py_script = (
        "import sys, tkinter as tk; "
        "from tkinter import filedialog; "
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
        "p = filedialog.askdirectory(title='Savegame-Ordner für FacMonitoring wählen', initialdir=sys.argv[1]); "
        "print(p or '')"
    )
    try:
        res = subprocess.run(
            [sys.executable, "-c", py_script, init],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=120,
        )
        chosen = (res.stdout or "").strip()
        if chosen:
            return str(Path(chosen))
    except Exception:
        pass
    return ""


def resolve_savegame_folders(cfg):
    folders = []
    custom = cfg.get("savegame_folder", "").strip()
    if custom:
        expanded = os.path.expanduser(os.path.expandvars(custom))
        if os.path.isdir(expanded):
            folders.append(Path(expanded))
    if cfg.get("auto_detect_standard_paths", True) or not folders:
        for p in STANDARD_PATHS:
            if os.path.isdir(p) and Path(p) not in folders:
                folders.append(Path(p))
    if BASE_DIR not in folders:
        folders.append(BASE_DIR)
    return folders


def find_newest_save(folders, session_name):
    candidates = []
    session_low = (session_name or "").lower().strip()
    for folder in folders:
        try:
            for sav in folder.rglob("*.sav"):
                if sav.is_file():
                    candidates.append(sav)
        except Exception:
            continue

    if not candidates:
        return None

    if session_low:
        matched = [p for p in candidates if session_low in p.name.lower()]
        if matched:
            candidates = matched

    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def wait_until_file_stable(path: Path, wait_sec: float = 1.5) -> bool:
    try:
        size1 = path.stat().st_size
        if wait_sec > 0:
            time.sleep(wait_sec)
        size2 = path.stat().st_size
        return size1 == size2 and size2 > 0
    except OSError:
        return False


def decompress_save(file_path: Path) -> bytes:
    with open(file_path, "rb") as f:
        data = f.read()

    magic = b"\xc1\x83\x2a\x9e"
    offset = 0
    blocks = []
    while True:
        idx = data.find(magic, offset)
        if idx == -1:
            break
        try:
            if data[idx + 49 : idx + 50] == b"\x78":
                comp_size, _ = struct.unpack_from("<QQ", data, idx + 33)
                zstart = idx + 49
            else:
                comp_size, _ = struct.unpack_from("<QQ", data, idx + 32)
                zstart = idx + 48
            blocks.append(zlib.decompress(data[zstart : zstart + comp_size]))
            offset = zstart + comp_size
        except Exception:
            offset = idx + 4
    return b"".join(blocks)


def format_coord_label(x_m: float, y_m: float) -> str:
    rx, ry = round(x_m), round(y_m)
    if math.hypot(x_m, y_m) < 400.0:
        return f"Zentrum ({rx}, {ry})"
    angle = math.degrees(math.atan2(-y_m, x_m))
    if -22.5 <= angle < 22.5:
        direction = "Ost"
    elif 22.5 <= angle < 67.5:
        direction = "Nord-Ost"
    elif 67.5 <= angle < 112.5:
        direction = "Nord"
    elif 112.5 <= angle < 157.5:
        direction = "Nord-West"
    elif angle >= 157.5 or angle < -157.5:
        direction = "West"
    elif -157.5 <= angle < -112.5:
        direction = "Süd-West"
    elif -112.5 <= angle < -67.5:
        direction = "Süd"
    else:
        direction = "Süd-Ost"
    return f"{direction} ({rx}, {ry})"


def assign_location_clusters(coords_map: dict, radius_m: float = 250.0) -> dict:
    clusters = []
    for inst, (x_m, y_m) in coords_map.items():
        placed = False
        for cl in clusters:
            if math.hypot(x_m - cl["cx"], y_m - cl["cy"]) <= radius_m:
                n = len(cl["members"])
                cl["cx"] = (cl["cx"] * n + x_m) / (n + 1)
                cl["cy"] = (cl["cy"] * n + y_m) / (n + 1)
                cl["members"].append(inst)
                placed = True
                break
        if not placed:
            clusters.append({"cx": x_m, "cy": y_m, "members": [inst]})

    inst_to_label = {}
    for cl in clusters:
        label = format_coord_label(cl["cx"], cl["cy"])
        for inst in cl["members"]:
            inst_to_label[inst] = label
    return inst_to_label


def parse_savegame(file_path: Path, previous_state: dict):
    raw = decompress_save(file_path)
    raw_len = len(raw)

    gen_classes = {
        b"Build_GeneratorFuel_C": ("Fuel Generator", 250.0),
        b"Build_GeneratorCoal_C": ("Coal Generator", 75.0),
        b"Build_GeneratorNuclear_C": ("Nuclear Power Plant", 2500.0),
        b"Build_GeneratorGeoThermal_C": ("Geothermal Generator", 200.0),
        b"Build_GeneratorBiomass_C": ("Biomasse-Brenner", 30.0),
        b"Build_GeneratorBiomass_Automated_C": ("Biomasse-Brenner", 30.0),
        b"Build_GeneratorIntegratedBiomass_C": ("HUB Biomasse-Brenner", 20.0),
        b"Build_AlienPowerBuilding_C": ("Alien Power Augmenter", 500.0),
    }
    miner_classes = {
        b"Build_MinerMk1_C": "Miner Mk.1",
        b"Build_MinerMk2_C": "Miner Mk.2",
        b"Build_MinerMk3_C": "Miner Mk.3",
    }

    header_pat = re.compile(
        rb"/Game/FactoryGame/Buildable/[^\x00]+?/[A-Za-z0-9_]+\.([A-Za-z0-9_]+)\x00"
        rb".{4}[^\x00]+?\x00"
        rb".{4}([^\x00]+?:PersistentLevel\.[A-Za-z0-9_.-]+)\x00",
        re.DOTALL,
    )

    gens = {}
    power_switch_map = {}    # inst_path -> cls_bytes
    actor_coords = {}
    actor_rot = {}           # inst_path -> yaw_deg
    built_prod_map = {}      # inst_path -> machine_type
    miner_map = {}           # inst_path -> "Miner Mk.1" / "Mk.2" / "Mk.3" / "Öl-Extraktor"
    cloud_depot_map = {}     # inst_path -> (x, y) or None
    extra_buildings_map = {} # inst_path -> cls_bytes
    station_coords = {}
    hub_coords = []          # (x, y) des HUBs
    container_map = {}       # inst_path -> "Lager Mk.1" / "Lager Mk.2"
    drone_station_map = {}   # inst_path -> "Drohnenhafen"
    truck_station_map = {}   # inst_path -> "LKW-Station"
    foundation_coords = []   # [(x, y), ...] für Fabrik-Bodenplatten auf der Karte
    wagon_instances = []     # Liste aller BP_FreightWagon_C Instanzen in Reihenfolge

    storage_power_count = 0
    storage_container_count = 0
    train_station_count = 0
    solid_platform_count = 0
    liquid_platform_count = 0
    drone_port_count = 0
    locomotive_count = 0
    wagon_count = 0
    drone_count = 0
    truck_station_count = 0
    tractor_count = 0
    truck_count = 0
    explorer_count = 0
    oil_pump_count = 0
    miner_counts = Counter()

    for m in header_pat.finditer(raw):
        cls_b = m.group(1)
        inst_path = m.group(2).decode("ascii", errors="ignore")

        pos_xy = None
        if m.end() + 36 <= raw_len:
            for base_off in (4, 0):
                need_tf = struct.unpack_from("<i", raw, m.end() + base_off)[0]
                if need_tf in (0, 1):
                    qx, qy, qz, qw, x_cm, y_cm, z_cm = struct.unpack_from("<fffffff", raw, m.end() + base_off + 4)
                    if (
                        math.isfinite(x_cm) and math.isfinite(y_cm) and math.isfinite(z_cm)
                        and abs(x_cm) < 1_000_000.0 and abs(y_cm) < 1_000_000.0 and abs(z_cm) < 500_000.0
                        and (abs(x_cm) > 1.0 or abs(y_cm) > 1.0)
                    ):
                        pos_xy = (x_cm / 100.0, y_cm / 100.0)
                        actor_coords[inst_path] = pos_xy
                        if math.isfinite(qx) and math.isfinite(qy) and math.isfinite(qz) and math.isfinite(qw):
                            yaw_d = math.degrees(math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz)))
                            if math.isfinite(yaw_d):
                                actor_rot[inst_path] = round(yaw_d)
                        break

        if cls_b in EXTRA_POWERED_BUILDINGS:
            extra_buildings_map[inst_path] = cls_b
        if cls_b in (b"Build_PowerSwitch_C", b"Build_PriorityPowerSwitch_C"):
            power_switch_map[inst_path] = cls_b
        if cls_b in gen_classes:
            gens[inst_path] = cls_b
        elif cls_b in PROD_CLASS_TO_NAME:
            built_prod_map[inst_path] = PROD_CLASS_TO_NAME[cls_b]
        elif cls_b in miner_classes:
            mtype = miner_classes[cls_b]
            miner_map[inst_path] = mtype
            miner_counts[mtype] += 1
        elif cls_b == b"Build_OilPump_C":
            miner_map[inst_path] = "Öl-Extraktor"
            oil_pump_count += 1
        elif cls_b == b"Build_CentralStorage_C":
            cloud_depot_map[inst_path] = pos_xy
        elif cls_b == b"Build_PowerStorageMk1_C":
            storage_power_count += 1
        elif cls_b == b"Build_HubTerminal_C":
            if pos_xy:
                hub_coords.append(pos_xy)
        elif cls_b.startswith(b"Build_Foundation") and pos_xy and len(foundation_coords) < 6000:
            foundation_coords.append([round(pos_xy[0]), round(pos_xy[1]), actor_rot.get(inst_path, 0)])
        elif cls_b in (b"Build_StorageContainerMk1_C", b"Build_StorageContainerMk2_C"):
            storage_container_count += 1
            container_map[inst_path] = "Lager Mk.2" if cls_b == b"Build_StorageContainerMk2_C" else "Lager Mk.1"
        elif cls_b == b"Build_TrainStation_C":
            train_station_count += 1
            if pos_xy:
                station_coords[inst_path] = pos_xy
        elif cls_b == b"Build_TrainDockingStation_C":
            solid_platform_count += 1
        elif cls_b == b"Build_TrainDockingStationLiquid_C":
            liquid_platform_count += 1
        elif cls_b == b"Build_DroneStation_C":
            drone_port_count += 1
            drone_station_map[inst_path] = "Drohnenhafen"
        elif cls_b == b"Build_TruckStation_C":
            truck_station_count += 1
            truck_station_map[inst_path] = "LKW-Station"
        elif cls_b == b"BP_Locomotive_C":
            locomotive_count += 1
        elif cls_b == b"BP_FreightWagon_C":
            wagon_count += 1
            wagon_instances.append(inst_path)
        elif cls_b == b"BP_DroneTransport_C":
            drone_count += 1
        elif cls_b == b"BP_Tractor_C":
            tractor_count += 1
        elif cls_b == b"BP_Truck_C":
            truck_count += 1
        elif cls_b == b"BP_Explorer_C":
            explorer_count += 1

    # Fahrzeuge (LKW/Traktoren/Züge/Drohnen) auch unter /Vehicle/ Pfad erfassen falls nicht unter /Buildable/
    veh_pat = re.compile(rb"/Game/FactoryGame/Buildable/Vehicle/[^\x00]+?/(BP_[A-Za-z0-9_]+)\.[A-Za-z0-9_]+\x00")
    if locomotive_count == 0 and tractor_count == 0 and truck_count == 0:
        for vm in veh_pat.finditer(raw):
            vb = vm.group(1)
            if vb == b"BP_Locomotive_C":
                locomotive_count += 1
            elif vb == b"BP_FreightWagon_C":
                wagon_count += 1
            elif vb == b"BP_Tractor_C":
                tractor_count += 1
            elif vb == b"BP_Truck_C":
                truck_count += 1
            elif vb == b"BP_Explorer_C":
                explorer_count += 1

    # 1a. Maschinen- & Gebäude-Anschlüsse vorab prüfen (Strom, Band/Rohr-Eingang & Ausgang)
    conn_pat = re.compile(
        rb"Persistent_Level:PersistentLevel\.(Build_(?:Smelter|Constructor|Assembler|Foundry|OilRefinery|Manufacturer|Blender|Packager|HadronCollider|Converter|QuantumEncoder|Miner|OilPump|WaterPump|FrackingSmasher|FrackingExtractor|PipelinePump|Generator|AlienPowerBuilding|PowerSwitch|PriorityPowerSwitch|DroneStation|TruckStation|ResourceSink|RadarTower|PipeHyperStart)[A-Za-z0-9_]+)\."
        rb"([A-Za-z0-9_]+)\x00"
    )
    conn_counts = Counter()
    for cm in conn_pat.finditer(raw):
        cname = cm.group(2)
        if cname in (b"InputInventory", b"OutputInventory", b"FuelInventory", b"CouponInventory", b"FGFactoryLegs", b"InventoryPotential", b"powerInfo"):
            continue
        conn_counts[(cm.group(1).decode("ascii", "ignore"), cname.decode("ascii", "ignore"))] += 1

    mach_conn = defaultdict(lambda: {
        "power": False,
        "belt_in": 0,
        "belt_out": 0,
        "pipe_in": 0,
        "pipe_out": 0,
        "pipe_any": 0,
    })
    for (short_inst, cname), cnt in conn_counts.items():
        if cnt > 2:
            low = cname.lower()
            if "power" in low:
                mach_conn[short_inst]["power"] = True
            elif "hyper" in low:
                continue
            elif "pipe" in low:
                mach_conn[short_inst]["pipe_any"] += 1
                if "input" in low or "in" in low:
                    mach_conn[short_inst]["pipe_in"] += 1
                elif "output" in low or "out" in low:
                    mach_conn[short_inst]["pipe_out"] += 1
            elif low.startswith("connection"):
                mach_conn[short_inst]["pipe_any"] += 1
            elif "input" in low or low.startswith("in"):
                mach_conn[short_inst]["belt_in"] += 1
            elif "output" in low or low.startswith("out"):
                mach_conn[short_inst]["belt_out"] += 1

    # 1b. Stromnetz-Kapazität auslesen
    body_start = raw.find(b"mCurrentRecipe") - 1_000_000
    if body_start < 0:
        body_start = 0

    pinfo_pat = re.compile(
        rb"mPowerInfo\x00\x0f\x00\x00\x00ObjectProperty\x00.{34}([^\x00]+?:PersistentLevel\.(Build_(?:Generator|AlienPower)[A-Za-z0-9_.-]+))\.powerInfo\x00",
        re.DOTALL,
    )
    pot_pat = re.compile(rb"mCurrentPotential\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)

    fuel_counts = Counter()
    fuel_mw = defaultdict(float)
    gen_pot_map = {}                        # g_path -> mCurrentPotential (Übertaktung)
    apa_boosted_paths = set()               # Alien Power Augmenter mit Alien Power Matrix (+30%)
    bio_active_fuel_mj = {}                 # g_path -> mCurrentFuelAmount (aktuell brennende MJ)
    bio_fueled_paths = set()                # Biomasse-Brenner die tatsächlich Brennstoff haben!
    gen_fuel_demand = defaultdict(float)    # base_material -> Verbrauch/min durch laufende Kraftwerke
    idle_gens = 0
    cur_fuel_pat = re.compile(rb"mCurrentFuelAmount\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    has_fuel_pat = re.compile(rb"mHasFuelCached\x00\x0d\x00\x00\x00BoolProperty\x00.{8}(.)", re.DOTALL)
    for m in pinfo_pat.finditer(raw, body_start):
        g_path = m.group(1).decode("ascii", errors="ignore")
        if g_path not in gens:
            # Fallback: Generator anhand des Instanznamens erkennen (z.B. HUB Biomasse-Brenner / neue Pfade)
            g_short_b = m.group(2)
            matched_cls = None
            for cand_cls in gen_classes:
                if g_short_b.startswith(cand_cls):
                    matched_cls = cand_cls
                    break
            if matched_cls is None:
                continue
            gens[g_path] = matched_cls
        before = raw[max(0, m.start() - 300) : m.start()]
        after = raw[m.end() : m.end() + 600]
        block = before + after
        pot = 1.0
        pot_m = pot_pat.search(block)
        if pot_m:
            val_p = struct.unpack("<f", pot_m.group(1))[0]
            if math.isfinite(val_p) and 0.01 <= val_p <= 3.0:
                pot = val_p
        gen_pot_map[g_path] = pot

        cls_b = gens[g_path]
        if cls_b == b"Build_GeneratorFuel_C":
            fuel_m = re.search(
                rb"mCurrentFuelClass\x00\x0f\x00\x00\x00ObjectProperty\x00.{17}/Game/FactoryGame/[^\x00]+?/([A-Za-z0-9_]+)\.[A-Za-z0-9_]+\x00",
                before,
                re.DOTALL,
            )
            if fuel_m:
                f_cls = fuel_m.group(1).decode("ascii", errors="ignore")
                fuel_counts[f_cls] += 1
                fuel_mw[f_cls] += 250.0 * pot
                if f_cls in FUEL_GEN_CONSUMPTION:
                    f_mat, f_rate = FUEL_GEN_CONSUMPTION[f_cls]
                    gen_fuel_demand[f_mat] += f_rate * pot
            else:
                idle_gens += 1
        elif cls_b == b"Build_GeneratorCoal_C":
            gen_fuel_demand["Kohle"] += 15.0 * pot
        elif cls_b == b"Build_GeneratorNuclear_C":
            if b"Desc_PlutoniumFuelRod" in block:
                gen_fuel_demand["Plutonium-Brennstab"] += 0.1 * pot
            elif b"Desc_FicsoniumFuelRod" in block:
                gen_fuel_demand["Ficsonium-Brennstab"] += 1.0 * pot
            else:
                gen_fuel_demand["Uran-Brennstab"] += 0.2 * pot
        elif cls_b == b"Build_AlienPowerBuilding_C":
            if b"Desc_AlienPowerMatrix" in block:
                apa_boosted_paths.add(g_path)
        elif cls_b in (b"Build_GeneratorBiomass_C", b"Build_GeneratorBiomass_Automated_C", b"Build_GeneratorIntegratedBiomass_C"):
            has_f = False
            cfm = cur_fuel_pat.search(before)
            if cfm:
                f_mj = struct.unpack("<f", cfm.group(1))[0]
                if math.isfinite(f_mj) and 0.0 < f_mj <= 2000.0:
                    bio_active_fuel_mj[g_path] = f_mj
                    has_f = True
            hfm = has_fuel_pat.search(before)
            if hfm and (hfm.group(1)[0] & 0x11) != 0:
                has_f = True
            if has_f:
                bio_fueled_paths.add(g_path)

    apa_paths = [p for p, v in gens.items() if v == b"Build_AlienPowerBuilding_C"]
    geo_paths = [p for p, v in gens.items() if v == b"Build_GeneratorGeoThermal_C"]
    coal_paths = [p for p, v in gens.items() if v == b"Build_GeneratorCoal_C"]
    bio_paths = [p for p, v in gens.items() if v in (b"Build_GeneratorBiomass_C", b"Build_GeneratorBiomass_Automated_C")]
    # HUB Biomasse-Brenner nur zählen, wenn aktiv per Stromkabel angeschlossen (Tutorial-Brenner sonst ausblenden)
    hub_bio_paths = [
        p for p, v in gens.items()
        if v == b"Build_GeneratorIntegratedBiomass_C" and mach_conn.get(short_actor(p), {}).get("power", False)
    ]
    nuke_paths = [p for p, v in gens.items() if v == b"Build_GeneratorNuclear_C"]

    apa_count = len(apa_paths)
    geo_count = len(geo_paths)
    coal_count = len(coal_paths)
    bio_count = len(bio_paths)
    hub_bio_count = len(hub_bio_paths)
    nuke_count = len(nuke_paths)

    coal_mw = sum(75.0 * gen_pot_map.get(p, 1.0) for p in coal_paths)
    bio_fueled_cnt = sum(1 for p in bio_paths if p in bio_fueled_paths)
    hub_bio_fueled_cnt = sum(1 for p in hub_bio_paths if p in bio_fueled_paths)
    bio_mw = sum(30.0 * gen_pot_map.get(p, 1.0) for p in bio_paths if p in bio_fueled_paths)
    hub_bio_mw = sum(20.0 * gen_pot_map.get(p, 1.0) for p in hub_bio_paths if p in bio_fueled_paths)
    nuke_mw = sum(2500.0 * gen_pot_map.get(p, 1.0) for p in nuke_paths)
    geo_mw = geo_count * 200.0
    apa_mw = apa_count * 500.0

    base_mw = sum(fuel_mw.values()) + apa_mw + geo_mw + coal_mw + bio_mw + hub_bio_mw + nuke_mw
    boost_pct = sum(30 if p in apa_boosted_paths else 10 for p in apa_paths)
    total_mw = round(base_mw * (1.0 + boost_pct / 100.0))

    fuel_labels = {
        "Desc_LiquidTurboFuel": "Turbo-Treibstoff",
        "Desc_RocketFuel": "Raketentreibstoff",
        "Desc_LiquidFuel": "Treibstoff",
        "Desc_LiquidBiofuel": "Flüssig-Biotreibstoff",
        "Desc_IonizedFuel": "Ionisierter Treibstoff",
    }
    sources = []
    for f_cls, cnt in fuel_counts.most_common():
        sources.append({"label": fuel_labels.get(f_cls, f_cls), "count": cnt, "mw": f"{round(fuel_mw[f_cls]):,} MW".replace(",", ".")})
    if coal_count:
        sources.append({"label": "Kohlekraftwerk", "count": coal_count, "mw": f"{round(coal_mw):,} MW".replace(",", ".")})
    if bio_count:
        if bio_fueled_cnt == 0:
            bio_mw_lbl = "0 MW (leer!)"
        elif bio_fueled_cnt < bio_count:
            bio_mw_lbl = f"{round(bio_mw):,} MW ({bio_fueled_cnt}/{bio_count} aktiv)".replace(",", ".")
        else:
            bio_mw_lbl = f"{round(bio_mw):,} MW".replace(",", ".")
        sources.append({"label": "Biomasse-Brenner", "count": bio_count, "mw": bio_mw_lbl})
    if hub_bio_count:
        if hub_bio_fueled_cnt == 0:
            hub_mw_lbl = "0 MW (leer!)"
        elif hub_bio_fueled_cnt < hub_bio_count:
            hub_mw_lbl = f"{round(hub_bio_mw):,} MW ({hub_bio_fueled_cnt}/{hub_bio_count} aktiv)".replace(",", ".")
        else:
            hub_mw_lbl = f"{round(hub_bio_mw):,} MW".replace(",", ".")
        sources.append({"label": "HUB Biomasse", "count": hub_bio_count, "mw": hub_mw_lbl})
    if apa_count:
        sources.append({"label": "Alien Augmenter", "count": apa_count, "mw": f"{round(apa_mw):,} MW +{boost_pct}%".replace(",", ".")})
    if geo_count:
        sources.append({"label": "Geothermie", "count": geo_count, "mw": f"~{round(geo_mw):,} MW".replace(",", ".")})
    if nuke_count:
        sources.append({"label": "Atomkraftwerk", "count": nuke_count, "mw": f"{round(nuke_mw):,} MW".replace(",", ".")})

    # 2. Produktionsmaschinen, Stromschalter & Stromkreise auslesen
    def read_str_prop_tag(blk: bytes) -> str:
        tm = re.search(rb"mBuildingTag\x00\x0c\x00\x00\x00StrProperty\x00.{9}(.{4})", blk, re.DOTALL)
        if not tm:
            return ""
        slen = struct.unpack("<i", tm.group(1))[0]
        pos = tm.end()
        if slen > 1 and slen < 120 and pos + slen <= len(blk):
            return blk[pos : pos + slen - 1].decode("utf-8", errors="ignore").strip()
        if slen < -1 and slen > -120 and pos + (-slen) * 2 <= len(blk):
            return blk[pos : pos + (-slen - 1) * 2].decode("utf-16-le", errors="ignore").strip()
        return ""

    on_switch_shorts = set()
    off_switch_shorts = {}
    switches_list = []
    sw_on_pat = re.compile(rb"mIsSwitchOn\x00\x0d\x00\x00\x00BoolProperty\x00.{8}(.)", re.DOTALL)
    sw_prio_pat = re.compile(rb"mPriority\x00\x0c\x00\x00\x00IntProperty\x00.{9}(.{4})", re.DOTALL)
    for sw_inst, sw_cls in power_switch_map.items():
        sw_short = short_actor(sw_inst)
        sw_tok = (sw_short + ".PowerConnection").encode("ascii", errors="ignore")
        idx = raw.find(sw_tok, body_start)
        is_on = False
        sw_tag = ""
        sw_prio = 0
        if idx != -1:
            sw_blk = raw[max(body_start, idx - 220) : min(raw_len, idx + 520)]
            m_on = sw_on_pat.search(sw_blk)
            is_on = bool(m_on and (m_on.group(1)[0] & 0x11) != 0)
            sw_tag = read_str_prop_tag(sw_blk)
            m_pr = sw_prio_pat.search(sw_blk)
            if m_pr:
                pv = struct.unpack("<i", m_pr.group(1))[0]
                if 0 <= pv <= 8:
                    sw_prio = pv
        is_prio = (sw_cls == b"Build_PriorityPowerSwitch_C")
        if not sw_tag:
            sw_tag = "Prioritäts-Schalter" if is_prio else "Stromschalter"
        if is_on:
            on_switch_shorts.add(sw_short)
        else:
            off_switch_shorts[sw_short] = sw_tag
        sw_pos = actor_coords.get(sw_inst)
        switches_list.append({
            "name": sw_tag,
            "isPriority": is_prio,
            "on": is_on,
            "priority": sw_prio,
            "loc": format_coord_label(sw_pos[0], sw_pos[1]) if sw_pos else "Map-weit",
        })

    # 2a. Stromkreise (FGPowerCircuit -> mComponents) prüfen:
    # Trennt echte gekappte Hauptleitungen von absichtlich ausgeschalteten Stromschaltern!
    unpowered_circuit_actors = set()
    switched_off_circuit_actors = {}
    mcomp_pat = re.compile(rb"mComponents\x00\x0e\x00\x00\x00ArrayProperty\x00")
    for mc in mcomp_pat.finditer(raw):
        end_pos = raw.find(b"\x05\x00\x00\x00None\x00", mc.end())
        if end_pos == -1:
            end_pos = min(raw_len, mc.end() + 500000)
        cid_pos = raw.find(b"mCircuitID\x00", mc.end(), end_pos)
        blk = raw[mc.end() : (cid_pos if cid_pos != -1 else end_pos)]
        comps = re.findall(rb"PersistentLevel\.([A-Za-z0-9_]+)\.[A-Za-z0-9_]+\x00", blk)
        if not comps:
            continue
        comp_strs = [c.decode("ascii", "ignore") for c in comps]
        has_power_source = any(
            cs.startswith((
                b"Build_Generator".decode("ascii"),
                "Build_AlienPower",
                "Build_PowerStorage",
                "Build_TrainStation",
            )) or (cs in on_switch_shorts)
            for cs in comp_strs
        )
        if not has_power_source:
            off_sw_names = [off_switch_shorts[cs] for cs in comp_strs if cs in off_switch_shorts]
            if off_sw_names:
                sw_lbl = off_sw_names[0]
                for cs in comp_strs:
                    switched_off_circuit_actors[cs] = sw_lbl
            else:
                for cs in comp_strs:
                    unpowered_circuit_actors.add(cs)

    # Alle im Gebäude manuell auf Standby (mIsProductionPaused = True) geschalteten Anlagen erkennen
    paused_short_actors = set()
    paused_bool_pat = re.compile(rb"mIsProductionPaused\x00\r\x00\x00\x00BoolProperty\x00\x00\x00\x00\x00\x00\x00\x00\x00[\x01\x10-\x1f]")
    pinfo_short_pat = re.compile(rb"PersistentLevel\.(Build_[A-Za-z0-9_]+)\.powerInfo\x00")
    for pm in paused_bool_pat.finditer(raw):
        hits = pinfo_short_pat.findall(raw[max(0, pm.start() - 1200) : pm.start()])
        if hits:
            sh_act = hits[-1].decode("ascii", errors="ignore")
            if not sh_act.startswith("Build_Elevator_"):
                paused_short_actors.add(sh_act)

    def get_missing_connections(inst_path: str, rec_cls: str = "", mach_type: str = "") -> list[str]:
        short = short_actor(inst_path)
        c = mach_conn.get(short)
        if not c:
            return ["Strom (Kabel fehlt)", "Förderband-Eingang", "Förderband-Ausgang"]
        missing = []
        if not c["power"]:
            missing.append("Strom (Kabel fehlt)")
        elif (short in unpowered_circuit_actors) and (short not in switched_off_circuit_actors):
            missing.append("Strom (Hauptleitung getrennt)")

        ports = get_expected_ports(rec_cls, mach_type) if rec_cls else None
        if ports is not None:
            req_bi, req_pi, req_bo, req_po = ports
            if req_bi > 0 and c["belt_in"] < req_bi:
                if req_bi == 1:
                    missing.append("Förderband-Eingang")
                else:
                    missing.append(f"Förderband-Eingang ({c['belt_in']}/{req_bi})")
            if req_pi > 0 and c["pipe_in"] < req_pi:
                if req_pi == 1:
                    missing.append("Wasser-/Rohr-Eingang")
                else:
                    missing.append(f"Wasser-/Rohr-Eingang ({c['pipe_in']}/{req_pi})")
            if req_bo > 0 and c["belt_out"] < req_bo:
                missing.append("Förderband-Ausgang")
            if req_po > 0 and c["pipe_out"] < req_po:
                missing.append("Rohr-Ausgang")
        else:
            if (c["belt_in"] + c["pipe_in"]) == 0:
                missing.append("Eingang (Band/Rohr)")
            if (c["belt_out"] + c["pipe_out"]) == 0:
                missing.append("Ausgang (Band/Rohr)")
        return missing

    recipe_pat = re.compile(
        rb"mCurrentRecipe\x00\x0f\x00\x00\x00ObjectProperty\x00.{17}/Game/FactoryGame/Recipes/[^\x00]+?/[A-Za-z0-9_]+\.(Recipe_[A-Za-z0-9_]+)\x00"
        rb"(.{0,750})",
        re.DOTALL,
    )
    mach_pinfo_pat = re.compile(rb"([^\x00]+?:PersistentLevel\.Build_[A-Za-z0-9_]+)\.powerInfo\x00")
    boost_pat = re.compile(rb"mCurrentProductionBoost\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    prog_pat = re.compile(rb"mCurrentManufacturingProgress\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    prod_dur_pat = re.compile(rb"mLastProductivityMeasurementProduceDuration\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    meas_dur_pat = re.compile(rb"mLastProductivityMeasurementDuration\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)

    raw_machines = []
    used_coords = {}
    matched_prod_instances = set()

    for m in recipe_pat.finditer(raw):
        rec = m.group(1).decode("ascii", errors="ignore")
        after = m.group(2)

        ctx_start = max(0, m.start() - 1200)
        ctx_end = min(raw_len, m.end() + 900)
        ctx = raw[ctx_start:ctx_end]
        inst_key = ""
        pm = mach_pinfo_pat.search(ctx)
        if pm:
            cand = pm.group(1).decode("ascii", errors="ignore")
            inst_key = cand
            matched_prod_instances.add(cand)
            if cand in actor_coords:
                used_coords[cand] = actor_coords[cand]

        pot = 1.0
        pot_m = pot_pat.search(after)
        if pot_m:
            vp = struct.unpack("<f", pot_m.group(1))[0]
            if math.isfinite(vp) and 0.01 <= vp <= 2.55:
                pot = vp

        prod_boost = 1.0
        bm = boost_pat.search(after)
        if bm:
            vb = struct.unpack("<f", bm.group(1))[0]
            if math.isfinite(vb) and 1.01 <= vb <= 2.05:
                prod_boost = vb

        is_paused = ((short_actor(inst_key) in paused_short_actors) if inst_key else False) or bool(
            paused_bool_pat.search(after)
        )
        sw_off_name = switched_off_circuit_actors.get(short_actor(inst_key), "") if inst_key else ""
        is_switched_off = bool(sw_off_name)
        is_inactive_intentional = is_paused or is_switched_off
        if rec in RECIPE_DB:
            _, _, _, rec_mach_type = RECIPE_DB[rec]
        else:
            _, _, _, rec_mach_type = pretty_recipe_fallback(rec, inst_key)
        missing_conns = get_missing_connections(inst_key, rec, rec_mach_type) if inst_key else []
        # Nur echte fehlende Anschlüsse (Strom / Eingang / Ausgang) zählen als kritische Störung,
        # NICHT normaler Rückstau (voller Ausgangspuffer am Ende einer Kette) oder Stromschalter AUS!
        has_conn_error = bool(missing_conns) and (not is_switched_off)
        is_low = False
        is_idle_no_mat = False
        real_eff = 0.0
        if not is_inactive_intentional and not has_conn_error:
            prog = 0.0
            prog_m = prog_pat.search(after)
            if prog_m:
                vp_prog = struct.unpack("<f", prog_m.group(1))[0]
                if math.isfinite(vp_prog) and 0.0 <= vp_prog <= 1.05:
                    prog = vp_prog

            p_m = prod_dur_pat.search(after)
            t_m = meas_dur_pat.search(after)
            p_dur = struct.unpack("<f", p_m.group(1))[0] if p_m else 0.0
            t_dur = struct.unpack("<f", t_m.group(1))[0] if t_m else 0.0
            if not math.isfinite(p_dur) or p_dur < 0.0:
                p_dur = 0.0
            if not math.isfinite(t_dur) or t_dur < 0.0:
                t_dur = 0.0

            if t_dur > 5.0:
                eff = min(1.0, p_dur / t_dur)
                if eff < 0.01 and prog <= 0.001:
                    # Alles angeschlossen, aber 0% Produktivität & kein laufender Zyklus -> wartet auf Material / Leerlauf
                    real_eff = 0.0
                    is_idle_no_mat = True
                elif eff < 0.01 and prog > 0.001:
                    # Gerade erst angelaufen (erster Zyklus läuft aktiv)
                    real_eff = 1.0
                else:
                    real_eff = 1.0 if eff >= 0.95 else eff
                    if 0.01 <= eff < 0.50:
                        is_low = True
            else:
                # Frisch gebaut (Messfenster <= 5s): nur als aktiv zählen, wenn schon ein Zyklus läuft oder bereits produziert wurde
                if prog > 0.001 or p_dur > 0.05:
                    real_eff = 1.0
                else:
                    real_eff = 0.0
                    is_idle_no_mat = True

            # Hand-befüllte Biomasse-/Biotreibstoff-Konstruktoren pausieren regulär, wenn Blätter/Holz alle oder Lager voll sind -> KEINE Störung!
            if rec in HAND_FED_BIOMASS_RECIPES:
                is_low = False
                is_idle_no_mat = False

        raw_machines.append((rec, inst_key, pot, prod_boost, real_eff, is_paused, is_switched_off, has_conn_error, is_low, is_idle_no_mat, missing_conns))

    # Auch Maschinen OHNE Rezept erfassen (Koordinaten-Cluster erweitern)
    no_recipe_machines = []
    for inst_path, mtype in built_prod_map.items():
        if inst_path not in matched_prod_instances:
            if inst_path in actor_coords:
                used_coords[inst_path] = actor_coords[inst_path]
            no_recipe_machines.append((inst_path, mtype, get_missing_connections(inst_path)))

    inst_to_loc = assign_location_clusters(used_coords, radius_m=250.0)

    stats = defaultdict(lambda: {"total": 0, "active": 0, "zero": 0, "paused": 0, "switched_off": 0, "low": 0, "idle": 0, "inst_sample": ""})
    loc_stats = defaultdict(lambda: {
        "total": 0, "active": 0, "zero": 0, "paused": 0, "switched_off": 0, "low": 0, "idle": 0,
        "curr_mw": 0.0, "max_mw": 0.0, "active_pot_sum": 0.0, "max_pot_sum": 0.0,
        "inst_sample": "", "missing_reasons": Counter(), "sw_names": Counter()
    })
    paused_prod_insts = set()

    for rec, inst_key, pot, prod_boost, real_eff, is_paused, is_switched_off, has_conn_error, is_low, is_idle_no_mat, missing_conns in raw_machines:
        loc_label = inst_to_loc.get(inst_key, "Map-weit")
        if rec in RECIPE_DB:
            _, _, _, mach_type = RECIPE_DB[rec]
        else:
            _, _, _, mach_type = pretty_recipe_fallback(rec, inst_key)

        base_p = MACHINE_BASE_POWER_MW.get(mach_type, 15.0)
        max_mach_mw = base_p * (pot ** 1.321928) * (prod_boost ** 2)
        is_producing = (not is_paused) and (not is_switched_off) and (not has_conn_error) and (real_eff > 0.01)
        curr_mach_mw = (max_mach_mw * real_eff) if is_producing else (0.0 if is_switched_off else 0.1)

        stats[rec]["total"] += 1
        if is_producing:
            stats[rec]["active"] += 1
        if not stats[rec]["inst_sample"] and inst_key:
            stats[rec]["inst_sample"] = inst_key

        entry = loc_stats[(loc_label, rec)]
        entry["total"] += 1
        entry["max_mw"] += max_mach_mw
        entry["curr_mw"] += curr_mach_mw
        entry["max_pot_sum"] += pot * prod_boost
        if is_producing:
            entry["active"] += 1
            entry["active_pot_sum"] += pot * prod_boost * real_eff
        if not entry["inst_sample"] and inst_key:
            entry["inst_sample"] = inst_key

        if is_switched_off:
            stats[rec]["switched_off"] += 1
            entry["switched_off"] += 1
            sw_lbl_here = switched_off_circuit_actors.get(short_actor(inst_key), "") if inst_key else ""
            if sw_lbl_here:
                entry["sw_names"][sw_lbl_here] += 1
            if inst_key:
                paused_prod_insts.add(inst_key)
        elif is_paused:
            stats[rec]["paused"] += 1
            entry["paused"] += 1
            if inst_key:
                paused_prod_insts.add(inst_key)
        elif has_conn_error:
            stats[rec]["zero"] += 1
            entry["zero"] += 1
            for r_lbl in missing_conns:
                entry["missing_reasons"][r_lbl] += 1
        elif is_idle_no_mat:
            stats[rec]["idle"] += 1
            entry["idle"] += 1
        elif is_low:
            stats[rec]["low"] += 1
            entry["low"] += 1

    productions = []
    alerts = []
    deactivated_entries = []
    used_off_switch_names = set()
    total_curr_power_mw = 0.0
    total_max_power_mw = 0.0
    total_paused = sum(d["paused"] for d in stats.values())
    total_switched_off = sum(d["switched_off"] for d in stats.values())
    total_low = sum(d["low"] for d in stats.values())

    for (loc_label, rec_cls), d in sorted(loc_stats.items(), key=lambda x: (-x[1]["total"], x[0][0])):
        if rec_cls in RECIPE_DB:
            name, base_rate, unit, machine = RECIPE_DB[rec_cls]
        else:
            name, base_rate, unit, machine = pretty_recipe_fallback(rec_cls, d["inst_sample"])

        actual_out = round(base_rate * d["active_pot_sum"], 2)
        max_out = round(base_rate * d["max_pot_sum"], 2)
        avg_rate = round(max_out / d["total"], 2) if d["total"] > 0 else base_rate

        line_curr_mw = round(d["curr_mw"], 1)
        line_max_mw = round(d["max_mw"], 1)
        total_curr_power_mw += line_curr_mw
        total_max_power_mw += line_max_mw

        issue = ""
        inactive_cnt = d["switched_off"] + d["paused"]
        inactive_parts = []
        if d["switched_off"] > 0:
            inactive_parts.append(f"{d['switched_off']}× Schalter aus")
        if d["paused"] > 0:
            inactive_parts.append(f"{d['paused']}× Standby")
        inactive_lbl = ", ".join(inactive_parts)

        if inactive_cnt > 0:
            sw_hint_parts = []
            if d["switched_off"] > 0:
                used_off_switch_names.update(d["sw_names"].keys())
                top_sw = ", ".join(k for k, _ in d["sw_names"].most_common(2)) if d["sw_names"] else "Stromschalter"
                sw_hint_parts.append(f"{d['switched_off']}× über Schalter ({top_sw}) getrennt")
            if d["paused"] > 0:
                sw_hint_parts.append(f"{d['paused']}× im Gebäude auf Standby geschaltet")
            deact_status = (
                "Schalter AUS"
                if (d["switched_off"] > 0 and d["paused"] == 0)
                else ("Standby (Aus)" if d["switched_off"] == 0 else "Schalter AUS / Standby")
            )
            deactivated_entries.append({
                "dept": loc_label,
                "target": f"{name} ({machine})",
                "count": f"{inactive_cnt} von {d['total']}",
                "affected": inactive_cnt,
                "status": deact_status,
                "hint": " · ".join(sw_hint_parts) + " (bewusst deaktiviert, keine Störung)",
            })

        if d["zero"] > 0:
            reasons_txt = ", ".join(f"{k} ({v}×)" if "fehlt" in k or "getrennt" in k else f"{k} fehlt ({v}×)" for k, v in d["missing_reasons"].most_common())
            issue = f"{d['zero']}× Anschluss fehlt"
            alerts.append({
                "severity": "crit",
                "category": "zero",
                "affected": d["zero"],
                "dept": loc_label,
                "target": f"{name} ({machine})",
                "count": f"{d['zero']} von {d['total']}",
                "status": "Anschluss fehlt",
                "hint": f"Nicht angeschlossen: {reasons_txt}",
            })
        elif d["low"] > 0:
            issue = f"{d['low']}× Zu wenig Nachschub"
            ports_here = get_expected_ports(rec_cls, machine)
            uses_pipes = (machine in FLUID_MACHINES) or (ports_here is not None and (ports_here[1] > 0 or ports_here[3] > 0))
            low_hint = (
                "Bekommt nicht genug Material/Flüssigkeit (Förderband, Rohr oder Pumpe/Förderhöhe prüfen) oder Ausgang (Band/Rohr) ist voll (Rückstau)"
                if uses_pipes else
                "Bekommt nicht genug Material (Miner oder Förderband zu langsam) oder Ausgang ist voll (Rückstau)"
            )
            alerts.append({
                "severity": "warn",
                "category": "low",
                "affected": d["low"],
                "dept": loc_label,
                "target": f"{name} ({machine})",
                "count": f"{d['low']} von {d['total']}",
                "status": "Zu wenig Nachschub / Rückstau",
                "hint": low_hint,
            })
        elif d["idle"] > 0:
            issue = f"{d['idle']}× Wartet auf Material"
            ports_here = get_expected_ports(rec_cls, machine)
            uses_pipes = (machine in FLUID_MACHINES) or (ports_here is not None and (ports_here[1] > 0 or ports_here[3] > 0))
            idle_hint = (
                "Strom, Rezept & Anschlüsse sind dran, aber 0% Produktion (kein Material/Flüssigkeit im Band/Rohr, Pumpe prüfen oder Ausgang voll)"
                if uses_pipes else
                "Strom, Rezept & Anschlüsse sind dran, aber 0% Produktion (kein Material auf dem Förderband oder Ausgang voll)"
            )
            alerts.append({
                "severity": "warn",
                "category": "idle",
                "affected": d["idle"],
                "dept": loc_label,
                "target": f"{name} ({machine})",
                "count": f"{d['idle']} von {d['total']}",
                "status": "Wartet auf Material",
                "hint": idle_hint,
            })

        productions.append({
            "dept": loc_label,
            "item": name,
            "machine": machine,
            "count": d["total"],
            "activeCount": d["active"],
            "idleCount": d["idle"],
            "inactiveCount": inactive_cnt,
            "inactiveLabel": inactive_lbl,
            "rate": avg_rate,
            "actualOutput": actual_out,
            "maxOutput": max_out,
            "unit": unit,
            "used": 0,
            "powerMW": line_curr_mw,
            "maxPowerMW": line_max_mw,
            "issue": issue,
        })

        if rec_cls in RECIPE_BYPRODUCTS:
            bp_name, bp_rate, bp_unit = RECIPE_BYPRODUCTS[rec_cls]
            productions.append({
                "dept": loc_label,
                "item": bp_name,
                "machine": f"{machine} (Beiprodukt)",
                "count": d["total"],
                "activeCount": d["active"],
                "rate": bp_rate,
                "actualOutput": round(bp_rate * d["active_pot_sum"], 2),
                "maxOutput": round(bp_rate * d["max_pot_sum"], 2),
                "unit": bp_unit,
                "used": 0,
                "powerMW": 0.0,
                "maxPowerMW": 0.0,
                "issue": "",
            })

    # 2b. Echte Netto-Verbrauchsrechnung (used / min) aus allen LAUFENDEN Abnehmer-Maschinen & Kraftwerken
    loc_demand = defaultdict(float)    # (loc_label, base_material) -> verbrauchte Menge/min
    global_demand = defaultdict(float) # base_material -> gesamte verbrauchte Menge/min

    for rec, inst_key, pot, _boost, real_eff, is_paused, is_switched_off, is_zero, is_low, _idle, _ in raw_machines:
        is_producing = (not is_paused) and (not is_switched_off) and (not is_zero) and (real_eff > 0.01)
        if not is_producing:
            continue
        inputs = RECIPE_INPUTS.get(rec)
        if not inputs:
            continue
        loc_label = inst_to_loc.get(inst_key, "Map-weit")
        for mat_name, base_in_rate in inputs:
            need = base_in_rate * pot * real_eff
            loc_demand[(loc_label, base_item_name(mat_name))] += need
            global_demand[base_item_name(mat_name)] += need

    # Kraftwerks-Verbrauch (Treibstoff, Turbo-, Raketen-, Ionisierter Treibstoff, Kohle, Uran-Brennstäbe) abziehen
    for f_mat, f_need in gen_fuel_demand.items():
        if f_need > 0.01:
            global_demand[base_item_name(f_mat)] += f_need

    # Verbrauch auf Produktionszeilen anrechnen:
    # 1) Zuerst lokaler Verbrauch am selben Standort, 2) Restlicher Map-weiter Verbrauch anteilig
    remaining_global = dict(global_demand)
    prod_by_base = defaultdict(list)
    for p_row in productions:
        bname = base_item_name(p_row["item"])
        prod_by_base[bname].append(p_row)
        local_need = loc_demand.get((p_row["dept"], bname), 0.0)
        if local_need > 0:
            take = min(p_row["actualOutput"], local_need)
            p_row["used"] = round(p_row["used"] + take, 2)
            loc_demand[(p_row["dept"], bname)] -= take
            remaining_global[bname] = max(0.0, remaining_global.get(bname, 0.0) - take)

    for bname, rem_need in remaining_global.items():
        if rem_need <= 0.01:
            continue
        rows = prod_by_base.get(bname, [])
        if not rows:
            continue
        total_free = sum(max(0.0, r["actualOutput"] - r["used"]) for r in rows)
        if total_free > 0.01:
            for r in rows:
                free_here = max(0.0, r["actualOutput"] - r["used"])
                share = (free_here / total_free) * rem_need
                r["used"] = round(r["used"] + share, 2)
        else:
            # Alle Produzenten sind bereits voll ausgelastet -> Defizit auf größten Produzenten buchen
            rows[0]["used"] = round(rows[0]["used"] + rem_need, 2)

    # Störungsmeldung für Maschinen OHNE Rezept (inkl. fehlender Anschlüsse), sofern nicht per Schalter/Standby deaktiviert
    paused_extra_count = 0
    switched_off_extra_count = 0
    no_rec_groups = defaultdict(lambda: {"cnt": 0, "missing": Counter()})
    no_rec_deact = defaultdict(lambda: {"sw": 0, "pa": 0, "sw_names": Counter()})
    for inst_path, mtype, miss in no_recipe_machines:
        loc_l = inst_to_loc.get(inst_path, "Map-weit")
        total_max_power_mw += MACHINE_BASE_POWER_MW.get(mtype, 15.0)
        nr_short = short_actor(inst_path)
        nr_sw = switched_off_circuit_actors.get(nr_short, "")
        nr_pa = (nr_short in paused_short_actors) and not bool(nr_sw)
        if nr_sw or nr_pa:
            paused_prod_insts.add(inst_path)
            if nr_sw:
                switched_off_extra_count += 1
                no_rec_deact[(loc_l, mtype)]["sw"] += 1
                no_rec_deact[(loc_l, mtype)]["sw_names"][nr_sw] += 1
                used_off_switch_names.add(nr_sw)
            else:
                paused_extra_count += 1
                no_rec_deact[(loc_l, mtype)]["pa"] += 1
            continue
        no_rec_groups[(loc_l, mtype)]["cnt"] += 1
        for r_lbl in miss:
            no_rec_groups[(loc_l, mtype)]["missing"][r_lbl] += 1
    for (loc_l, mtype), info in sorted(no_rec_groups.items(), key=lambda x: -x[1]["cnt"]):
        miss_txt = ", ".join(f"{k} ({v}×)" if "fehlt" in k or "getrennt" in k else f"{k} fehlt ({v}×)" for k, v in info["missing"].most_common())
        hint_s = f"Kein Rezept eingestellt · Außerdem: {miss_txt}" if miss_txt else "Strom & Bänder dran, aber noch kein Rezept gewählt"
        alerts.append({
            "severity": "warn",
            "category": "norecipe",
            "affected": info["cnt"],
            "dept": loc_l,
            "target": f"{mtype} (kein Rezept)",
            "count": f"{info['cnt']} Anlage(n)",
            "status": "Kein Rezept gewählt",
            "hint": hint_s,
        })
    for (loc_l, mtype), d_nr in sorted(no_rec_deact.items(), key=lambda x: -(x[1]["sw"] + x[1]["pa"])):
        cnt_nr = d_nr["sw"] + d_nr["pa"]
        nr_parts = []
        if d_nr["sw"] > 0:
            top_sw = ", ".join(k for k, _ in d_nr["sw_names"].most_common(2)) if d_nr["sw_names"] else "Stromschalter"
            nr_parts.append(f"{d_nr['sw']}× über Schalter ({top_sw}) getrennt")
        if d_nr["pa"] > 0:
            nr_parts.append(f"{d_nr['pa']}× im Gebäude auf Standby")
        deactivated_entries.append({
            "dept": loc_l,
            "target": f"{mtype} (ohne Rezept)",
            "count": f"{cnt_nr} Anlage(n)",
            "affected": cnt_nr,
            "status": "Schalter AUS" if d_nr["pa"] == 0 else ("Standby (Aus)" if d_nr["sw"] == 0 else "Schalter AUS / Standby"),
            "hint": " · ".join(nr_parts) + " (bewusst deaktiviert, keine Störung)",
        })

    if idle_gens > 0:
        alerts.append({
            "severity": "crit",
            "category": "gen",
            "affected": idle_gens,
            "dept": "Kraftwerk",
            "target": "Treibstoff-Generator (Leerlauf)",
            "count": f"{idle_gens} Anlage(n)",
            "status": "Kein Brennstoff",
            "hint": "Rohr fehlt oder Treibstoffleitung nicht angeschlossen (0 MW)",
        })


    # 3. Miner (Standort, Takt %, Energiefragmente, Ressource) & Map-Ressourcen live auslesen
    item_cls_pat = re.compile(rb"/Game/FactoryGame/Resource/[^\x00]+?/(Desc_[A-Za-z0-9_]+)\.Desc_[A-Za-z0-9_]+\x00")
    ext_res_pat = re.compile(rb"mExtractableResource\x00\x0f\x00\x00\x00ObjectProperty\x00.{10,160}?([A-Za-z0-9_]+)\x00", re.DOTALL)

    # Hilfstabelle: Positionen von Rezept-Maschinen für Nahbereichs-Fallback (wenn Miner-Puffer leer ist)
    recipe_to_ore_hint = {
        "Recipe_IngotIron_C": ("iron", "Eisenerz"),
        "Recipe_Alternate_PureIronIngot_C": ("iron", "Eisenerz"),
        "Recipe_IngotCopper_C": ("copper", "Kupfererz"),
        "Recipe_Alternate_PureCopperIngot_C": ("copper", "Kupfererz"),
        "Recipe_Concrete_C": ("stone", "Kalkstein"),
        "Recipe_Alternate_WetConcrete_C": ("stone", "Kalkstein"),
        "Recipe_IngotSteel_C": ("coal", "Kohle"),
        "Recipe_IngotCaterium_C": ("caterium", "Cateriumerz"),
        "Recipe_Alternate_PureCateriumIngot_C": ("caterium", "Cateriumerz"),
        "Recipe_QuartzCrystal_C": ("quartz", "Rohquarz"),
        "Recipe_Silica_C": ("quartz", "Rohquarz"),
        "Recipe_AluminaSolution_C": ("bauxite", "Bauxit"),
        "Recipe_Alternate_SloppyAlumina_C": ("bauxite", "Bauxit"),
    }
    prod_ore_anchors = []
    for rec, inst_key, _, _, _, _, _, _, _, _, _ in raw_machines:
        if rec in recipe_to_ore_hint and inst_key in actor_coords:
            prod_ore_anchors.append((actor_coords[inst_key], recipe_to_ore_hint[rec]))
    for g_inst, g_cls in gens.items():
        if g_cls == b"Build_GeneratorCoal_C" and g_inst in actor_coords:
            prod_ore_anchors.append((actor_coords[g_inst], ("coal", "Kohle")))

    # Einmalig alle mExtractableResource / Miner-Blöcke über den gesamten raw-Stream zuordnen
    resource_used = Counter()
    miners_list = []
    switched_off_miners_count = 0
    paused_miners_count = 0

    res_name_tokens = [
        ("iron", "Eisenerz", b"iron"),
        ("copper", "Kupfererz", b"copper"),
        ("stone", "Kalkstein", b"stone"),
        ("stone", "Kalkstein", b"limestone"),
        ("coal", "Kohle", b"coal"),
        ("caterium", "Cateriumerz", b"caterium"),
        ("caterium", "Cateriumerz", b"gold"),
        ("quartz", "Rohquarz", b"quartz"),
        ("sulfur", "Schwefel", b"sulfur"),
        ("bauxite", "Bauxit", b"bauxite"),
        ("uranium", "Uran", b"uranium"),
        ("sam", "SAM-Erz", b"sam"),
    ]

    for m_inst, mtype in miner_map.items():
        pos = actor_coords.get(m_inst)
        loc_str = format_coord_label(pos[0], pos[1]) if pos else "Map-weit"
        pot = 1.0
        res_key = ""
        res_name = ""
        res_estimated = False

        # Suche Miner-Body im gesamten Stream (nicht ab body_start!)
        p_token = (m_inst + ".powerInfo\x00").encode("ascii", errors="ignore")
        idx = raw.find(p_token)
        if idx != -1:
            block = raw[max(0, idx - 800) : min(raw_len, idx + 1200)]
            pm = pot_pat.search(block)
            if pm:
                vp = struct.unpack("<f", pm.group(1))[0]
                if math.isfinite(vp) and 0.01 <= vp <= 2.55:
                    pot = vp
            # 1. Versuch: Direktes Erz-Item im Miner-Block
            for im in item_cls_pat.finditer(block):
                cand_cls = im.group(1).decode("ascii", errors="ignore")
                if cand_cls in ORE_CLASS_TO_NODE_KEY:
                    res_key = ORE_CLASS_TO_NODE_KEY[cand_cls]
                    res_name = pretty_item_name(cand_cls)
                    break
            # 2. Versuch: Hinweis im mExtractableResource-Namen
            if not res_key:
                em = ext_res_pat.search(block)
                if em:
                    eb = em.group(1).lower()
                    for rk, rlbl, tok in res_name_tokens:
                        if tok in eb:
                            res_key, res_name = rk, rlbl
                            break

        if mtype == "Öl-Extraktor":
            res_key = "oil"
            res_name = "Rohöl"
        elif not res_key and pos and prod_ore_anchors:
            # 3. Versuch (Heuristik): Nächste Erz-verarbeitende Anlage im 180m-Umkreis
            best_d = 350.0
            best_hint = None
            for (ax, ay), hint in prod_ore_anchors:
                d_m = math.hypot(ax - pos[0], ay - pos[1])
                if d_m < best_d:
                    best_d = d_m
                    best_hint = hint
            if best_hint:
                res_key, res_name = best_hint[0], best_hint[1] + " (geschätzt)"
                res_estimated = True

        if not res_name:
            res_name = "Erz nicht im Puffer"

        if res_key:
            resource_used[res_key] += 1

        clock_pct = round(pot * 100)
        shards = shards_from_clock(pot)
        m_mw = round(MACHINE_BASE_POWER_MW.get(mtype, 15.0) * (pot ** 1.321928), 1)
        total_max_power_mw += m_mw

        short_m = short_actor(m_inst)
        mc_info = mach_conn.get(short_m)
        miner_sw_name = switched_off_circuit_actors.get(short_m, "")
        miner_switched_off = bool(miner_sw_name)
        miner_paused = (short_m in paused_short_actors) and not miner_switched_off
        miner_inactive = miner_switched_off or miner_paused
        miner_missing = []
        if not mc_info or not mc_info["power"]:
            miner_missing.append("Strom (Kabel fehlt)")
        elif (short_m in unpowered_circuit_actors) and not miner_inactive:
            miner_missing.append("Strom (Hauptleitung getrennt)")
        if mtype == "Öl-Extraktor":
            if not mc_info or mc_info["pipe_any"] == 0:
                miner_missing.append("Rohr-Ausgang")
        else:
            if not mc_info or mc_info["belt_out"] == 0:
                miner_missing.append("Förderband-Ausgang")

        miner_ok = len(miner_missing) == 0
        if miner_inactive:
            if miner_switched_off:
                switched_off_miners_count += 1
                used_off_switch_names.add(miner_sw_name)
                m_hint = f"Über Schalter ({miner_sw_name}) getrennt (bewusst deaktiviert, keine Störung)"
            else:
                paused_miners_count += 1
                m_hint = "Im Gebäude auf Standby geschaltet (bewusst deaktiviert, keine Störung)"
            deactivated_entries.append({
                "dept": loc_str,
                "target": f"{res_name} ({mtype})",
                "count": "1 Anlage",
                "affected": 1,
                "status": "Schalter AUS" if miner_switched_off else "Standby (Aus)",
                "hint": m_hint,
            })
        elif miner_ok:
            total_curr_power_mw += m_mw
        else:
            total_curr_power_mw += 0.1
            alerts.append({
                "severity": "crit",
                "category": "zero",
                "affected": 1,
                "dept": loc_str,
                "target": f"{res_name} ({mtype})",
                "count": "1 von 1",
                "status": "Anschluss fehlt",
                "hint": "Nicht angeschlossen: " + ", ".join(r if ("fehlt" in r or "getrennt" in r) else f"{r} fehlt" for r in miner_missing),
            })

        miners_list.append({
            "type": mtype,
            "resource": res_name,
            "loc": loc_str,
            "clockPct": clock_pct,
            "shards": shards,
            "powerMW": 0.0 if miner_inactive else (m_mw if miner_ok else 0.1),
            "estimated": res_estimated,
            "switchedOff": miner_inactive,
            "ok": miner_ok or miner_inactive,
        })

    # 3b. Alle weiteren strombetriebenen Gebäude (Wasser-Extraktor, Pumpen, Kraftwerke, Logistik, Schredder, Radar, Hypertube) prüfen
    extra_coords = {inst: actor_coords[inst] for inst in extra_buildings_map if inst in actor_coords}
    extra_inst_to_loc = assign_location_clusters(extra_coords, radius_m=250.0)
    extra_totals = Counter()
    extra_faults = defaultdict(lambda: {"cnt": 0, "reasons": Counter()})
    extra_deact_groups = defaultdict(lambda: {"sw": 0, "pa": 0, "sw_names": Counter()})

    for e_inst, cls_b in extra_buildings_map.items():
        short_e = short_actor(e_inst)
        ec = mach_conn.get(short_e)
        # HUB Tutorial-Biomasse-Brenner ohne angeschlossenes Kabel komplett ignorieren
        if cls_b == b"Build_GeneratorIntegratedBiomass_C" and (not ec or not ec["power"]):
            continue
        b_label, needs_pwr, is_gen, needs_in, needs_pipe = EXTRA_POWERED_BUILDINGS[cls_b]
        loc_e = extra_inst_to_loc.get(e_inst, "Map-weit")
        extra_totals[(loc_e, b_label)] += 1
        # Über Stromschalter oder Standby absichtlich ausgeschaltete Anlagen nicht als Störung melden
        e_sw_name = switched_off_circuit_actors.get(short_e, "") if not is_gen else ""
        e_paused = (short_e in paused_short_actors) and not bool(e_sw_name)
        if e_sw_name or e_paused:
            if e_sw_name:
                switched_off_extra_count += 1
                extra_deact_groups[(loc_e, b_label)]["sw"] += 1
                extra_deact_groups[(loc_e, b_label)]["sw_names"][e_sw_name] += 1
                used_off_switch_names.add(e_sw_name)
            else:
                paused_extra_count += 1
                extra_deact_groups[(loc_e, b_label)]["pa"] += 1
            continue

        miss = []
        if needs_pwr:
            if not ec or not ec["power"]:
                miss.append("Strom (Kabel fehlt)")
            elif (not is_gen) and (short_e in unpowered_circuit_actors):
                miss.append("Strom (Hauptleitung getrennt)")
        if needs_in and (not ec or ec["belt_in"] == 0):
            miss.append("Förderband-Eingang")
        if needs_pipe and (not ec or ec["pipe_any"] == 0):
            miss.append("Wasser-/Rohr-Anschluss")

        if miss:
            extra_faults[(loc_e, b_label)]["cnt"] += 1
            for r_lbl in miss:
                extra_faults[(loc_e, b_label)]["reasons"][r_lbl] += 1

    for (loc_e, b_label), info in sorted(extra_faults.items(), key=lambda x: (-x[1]["cnt"], x[0][1])):
        tot_here = extra_totals[(loc_e, b_label)]
        reasons_txt = ", ".join(f"{k} ({v}×)" if "fehlt" in k or "getrennt" in k else f"{k} fehlt ({v}×)" for k, v in info["reasons"].most_common())
        alerts.append({
            "severity": "crit",
            "category": "zero",
            "affected": info["cnt"],
            "dept": loc_e,
            "target": b_label,
            "count": f"{info['cnt']} von {tot_here}",
            "status": "Anschluss fehlt",
            "hint": f"Nicht angeschlossen: {reasons_txt}",
        })

    for (loc_e, b_label), d_ex in sorted(extra_deact_groups.items(), key=lambda x: -(x[1]["sw"] + x[1]["pa"])):
        cnt_ex = d_ex["sw"] + d_ex["pa"]
        tot_here = extra_totals[(loc_e, b_label)]
        ex_parts = []
        if d_ex["sw"] > 0:
            top_sw = ", ".join(k for k, _ in d_ex["sw_names"].most_common(2)) if d_ex["sw_names"] else "Stromschalter"
            ex_parts.append(f"{d_ex['sw']}× über Schalter ({top_sw}) getrennt")
        if d_ex["pa"] > 0:
            ex_parts.append(f"{d_ex['pa']}× im Gebäude auf Standby geschaltet")
        deactivated_entries.append({
            "dept": loc_e,
            "target": b_label,
            "count": f"{cnt_ex} von {tot_here}",
            "affected": cnt_ex,
            "status": "Schalter AUS" if d_ex["pa"] == 0 else ("Standby (Aus)" if d_ex["sw"] == 0 else "Schalter AUS / Standby"),
            "hint": " · ".join(ex_parts) + " (bewusst deaktiviert, keine Störung)",
        })

    for s_off in switches_list:
        if (not s_off["on"]) and (s_off["name"] not in used_off_switch_names):
            sw_kind = "Prioritäts-Schalter" if s_off["isPriority"] else "Stromschalter"
            deactivated_entries.append({
                "dept": s_off["loc"],
                "target": f"{s_off['name']} ({sw_kind})",
                "count": "Schalter AUS",
                "affected": 0,
                "status": "Schalter AUS",
                "hint": "Stromschalter steht auf AUS (bewusst deaktiviert, keine Störung)",
            })

    resource_used["geyser"] = geo_count
    total_miners = sum(miner_counts.values())
    assigned_miners = sum(v for k, v in resource_used.items() if k not in ("oil", "geyser"))
    unassigned_miners = max(0, total_miners - assigned_miners)

    nodes_list = []
    for tpl in WORLD_NODES_TEMPLATE:
        u = min(tpl["total"], int(resource_used.get(tpl["key"], 0)))
        nodes_list.append({
            "tier": tpl["tier"],
            "name": tpl["name"],
            "total": tpl["total"],
            "impure": tpl["impure"],
            "normal": tpl["normal"],
            "pure": tpl["pure"],
            "used": u,
            "free": max(0, tpl["total"] - u),
        })

    # Festplatten (Drop Pods)
    drop_pod_opened = 0
    pod_pat = re.compile(rb"mHasBeenOpened\x00\r\x00\x00\x00BoolProperty\x00\x00\x00\x00\x00\x00\x00\x00\x00[\x01\x10-\x1f]")
    for pm in pod_pat.finditer(raw):
        ctx = raw[max(0, pm.start() - 500) : min(raw_len, pm.end() + 200)]
        if b"DropPod" in ctx or b"mRepairItem" in ctx or b"mPowerConsumption" in ctx:
            drop_pod_opened += 1
    if drop_pod_opened == 0:
        drop_pod_opened = min(TOTAL_WORLD_HARD_DRIVES, len(pod_pat.findall(raw)))
    drop_pod_opened = min(TOTAL_WORLD_HARD_DRIVES, drop_pod_opened)

    hard_drives_data = {
        "collected": drop_pod_opened,
        "total": TOTAL_WORLD_HARD_DRIVES,
        "remaining": max(0, TOTAL_WORLD_HARD_DRIVES - drop_pod_opened),
        "minersMk1": miner_counts.get("Miner Mk.1", 0),
        "minersMk2": miner_counts.get("Miner Mk.2", 0),
        "minersMk3": miner_counts.get("Miner Mk.3", 0),
        "oilPumps": oil_pump_count,
        "totalMiners": total_miners,
        "unassignedMiners": unassigned_miners,
    }

    # 4. Cloud / Dimensionsdepot (Mercer-Container / Build_CentralStorage_C)
    cloud_depots = []
    num_items_pat = re.compile(rb"NumItems\x00\x0c\x00\x00\x00IntProperty\x00\x04\x00\x00\x00\x00\x00\x00\x00\x00(.{4})", re.DOTALL)
    for c_inst, pos in cloud_depot_map.items():
        loc_str = format_coord_label(pos[0], pos[1]) if pos else "Map-weit"
        # Suche zugehöriges Inventar des Dimensionsdepots
        item_name = "Leer / Kein Material"
        qty = 0
        c_tok = (c_inst + ".").encode("ascii", errors="ignore")
        c_idx = raw.find(c_tok)
        if c_idx != -1:
            cblock = raw[c_idx : min(raw_len, c_idx + 1800)]
            im = item_cls_pat.search(cblock)
            if im:
                item_name = pretty_item_name(im.group(1).decode("ascii", errors="ignore"))
                nm = num_items_pat.search(cblock[im.end() : im.end() + 200])
                if nm:
                    val_n = struct.unpack("<i", nm.group(1))[0]
                    if 0 <= val_n <= 10000:
                        qty = val_n
        is_feeding = (item_name != "Leer / Kein Material") and (qty > 0)
        cloud_depots.append({
            "item": item_name,
            "loc": loc_str,
            "bufferQty": qty,
            "status": "✓ Liefert (Puffer voll)" if is_feeding else "⚠ Leer / Kein Nachschub",
            "ok": is_feeding,
        })
    cloud_depots.sort(key=lambda x: (x["ok"], x["item"]))

    # 5. Logistik: Züge (mit Waggons & Strom), Drohnen (getrennt) & LKW/Traktoren (getrennt)
    stations = []
    seen_stations = set()
    station_name_to_xy = {}
    station_prop_pat = re.compile(rb"mStationName\x00\x0d\x00\x00\x00TextProperty\x00")
    st_inst_pat = re.compile(rb"([^\x00]+?:PersistentLevel\.Build_TrainStation_C_[0-9]+)")
    for sm in station_prop_pat.finditer(raw):
        found_name = extract_fstring_from_textprop(raw[sm.end() : sm.end() + 220])
        if found_name and found_name.lower() not in seen_stations:
            seen_stations.add(found_name.lower())
            ctx = raw[max(0, sm.start() - 600) : min(raw_len, sm.end() + 600)]
            im = st_inst_pat.search(ctx)
            loc_str = "Bahnhof (aus Savegame)"
            if im:
                s_inst = im.group(1).decode("ascii", errors="ignore")
                if s_inst in station_coords:
                    xy = station_coords[s_inst]
                    station_name_to_xy[found_name] = xy
                    loc_str = format_coord_label(xy[0], xy[1])
            stations.append({"name": found_name, "role": loc_str, "status": "Aktiv", "ok": True})

    if not stations and train_station_count > 0:
        for idx in range(1, train_station_count + 1):
            stations.append({"name": f"Bahnhof #{idx}", "role": "Zug-Bahnhof", "status": "Aktiv", "ok": True})

    # 5a. Waggons auslesen (im Objekt-Body ab body_start nach Inventar-Items suchen, nicht im Header!)
    wagons_list = []
    wagon_cargo_map = {}  # short_name (z.B. BP_FreightWagon_C_1234) -> dict
    for w_idx, w_inst in enumerate(wagon_instances, 1):
        w_short = w_inst.split(":PersistentLevel.")[-1] if ":PersistentLevel." in w_inst else w_inst
        w_short_b = w_short.encode("ascii", errors="ignore")
        w_items = Counter()

        # Suche gezielt im Body-Bereich nach allen Vorkommen des Waggons (z.B. mStorageInventory / InventoryStacks)
        search_pos = body_start
        checked = 0
        while checked < 8:
            pos = raw.find(w_short_b, search_pos)
            if pos == -1:
                break
            checked += 1
            wblock = raw[max(0, pos - 300) : min(raw_len, pos + 4500)]
            for im in item_cls_pat.finditer(wblock):
                iname = pretty_item_name(im.group(1).decode("ascii", errors="ignore"))
                w_items[iname] += 1
            if w_items:
                break
            search_pos = pos + len(w_short_b)

        main_item = w_items.most_common(1)[0][0] if w_items else "Leer / kein Material erkannt"
        w_entry = {
            "nr": w_idx,
            "id": w_short,
            "item": main_item,
            "hasCargo": bool(w_items),
        }
        wagons_list.append(w_entry)
        wagon_cargo_map[w_short] = w_entry

    # 5b. Plattform-Durchsatz (/ min) mit Material-Erkennung (vor Zug-Liste, damit Züge Durchsatz zuordnen können)
    load_rate_pat = re.compile(rb"mSmoothedLoadRate\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    unload_rate_pat = re.compile(rb"mSmoothedUnloadRate\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)

    total_load_rate = 0.0
    total_unload_rate = 0.0
    active_load_platforms = 0
    active_unload_platforms = 0
    cargo_items_counter = Counter()
    platform_flows = []
    item_load_rates = defaultdict(float)
    item_unload_rates = defaultdict(float)

    for kind, pat in (("Beladung", load_rate_pat), ("Entladung", unload_rate_pat)):
        for rm in pat.finditer(raw):
            val = struct.unpack("<f", rm.group(1))[0]
            if math.isfinite(val) and 0.05 < val < 50000.0:
                if kind == "Beladung":
                    total_load_rate += val
                    active_load_platforms += 1
                else:
                    total_unload_rate += val
                    active_unload_platforms += 1
                ctx = raw[max(0, rm.start() - 2500) : min(raw_len, rm.end() + 2500)]
                found_items = []
                for im in item_cls_pat.finditer(ctx):
                    iname = pretty_item_name(im.group(1).decode("ascii", errors="ignore"))
                    cargo_items_counter[iname] += 1
                    if iname not in found_items:
                        found_items.append(iname)
                main_flow_item = found_items[0] if found_items else "Material nicht im Plattform-Puffer"
                if found_items:
                    if kind == "Beladung":
                        item_load_rates[main_flow_item] += val
                    else:
                        item_unload_rates[main_flow_item] += val
                platform_flows.append({
                    "type": kind,
                    "rate": round(val, 1),
                    "item": main_flow_item,
                })

    platform_flows.sort(key=lambda x: -x["rate"])

    # 5c. Zugnamen, Waggons & Material je Zug, Fahrplan-Routen (A -> B), Fahrzeit & Durchsatz/min
    # Zuerst FGTrainStationIdentifier -> Bahnhofsname mappen (über Nachbarschafts-ID zu Build_TrainStation_C)
    st_num_to_name = {}
    for sm in station_prop_pat.finditer(raw):
        found_name = extract_fstring_from_textprop(raw[sm.end() : sm.end() + 220])
        if found_name:
            ctx = raw[max(0, sm.start() - 500) : min(raw_len, sm.end() + 500)]
            im = re.search(rb"Build_TrainStation_C_([0-9]+)", ctx)
            if im:
                st_num_to_name[int(im.group(1))] = found_name

    def resolve_station_id(st_id_num: int) -> str:
        for delta in (2, 1, 0, -1, -2, 3, -3, 4, -4):
            if (st_id_num + delta) in st_num_to_name:
                return st_num_to_name[st_id_num + delta]
        return ""

    # Alle TimeTable-Objekte -> Liste der Haltestellen-Namen auslesen
    timetable_stops = {}
    for m_stops in re.finditer(rb"mStops\x00", raw):
        blk_before = raw[max(0, m_stops.start() - 250) : m_stops.start()]
        blk_after = raw[m_stops.end() : min(raw_len, m_stops.end() + 1800)]
        stop_ids = [int(x) for x in re.findall(rb"FGTrainStationIdentifier_([0-9]+)", blk_after)]
        stop_names = []
        for sid in stop_ids:
            sn = resolve_station_id(sid)
            if sn and sn not in stop_names:
                stop_names.append(sn)
        if stop_names:
            tm_ref = re.search(rb"FGRailroadTimeTable_([0-9]+)", blk_before + blk_after)
            if tm_ref:
                timetable_stops["FGRailroadTimeTable_" + tm_ref.group(1).decode()] = stop_names
            else:
                timetable_stops[f"idx_{len(timetable_stops)}"] = stop_names

    trains_list = []
    seen_trains = set()
    train_name_pat = re.compile(rb"mTrainName\x00\x0d\x00\x00\x00TextProperty\x00")
    train_autopilot_pat = re.compile(rb"mIsSelfDrivingEnabled\x00\r\x00\x00\x00BoolProperty\x00\x00\x00\x00\x00\x00\x00\x00\x00[\x01\x10-\x1f]")

    for tm in train_name_pat.finditer(raw):
        tname = extract_fstring_from_textprop(raw[tm.end() : tm.end() + 220])
        if tname and tname.lower() not in seen_trains:
            seen_trains.add(tname.lower())
            ctx = raw[max(0, tm.start() - 900) : min(raw_len, tm.end() + 1800)]
            self_driving = bool(train_autopilot_pat.search(ctx))

            # Waggons & Loks dieses Zugs in Reihenfolge erfassen
            seen_w_ids = []
            for wid_b in re.findall(rb"BP_FreightWagon_C_[0-9]+", ctx):
                wid = wid_b.decode("ascii", errors="ignore")
                if wid not in seen_w_ids:
                    seen_w_ids.append(wid)
            t_wagons = len(seen_w_ids)
            t_locos = len(set(re.findall(rb"BP_Locomotive_C_[0-9]+", ctx)))

            # Fracht pro Waggon dieses Zugs zuordnen
            train_wagon_details = []
            train_materials = []
            for wi, wid in enumerate(seen_w_ids, 1):
                w_info = wagon_cargo_map.get(wid)
                if w_info and w_info["hasCargo"]:
                    item_lbl = w_info["item"]
                    train_wagon_details.append({"nr": wi, "item": item_lbl, "hasCargo": True})
                    if item_lbl not in train_materials:
                        train_materials.append(item_lbl)
                else:
                    train_wagon_details.append({"nr": wi, "item": "Leer / unterwegs", "hasCargo": False})

            # Route über TimeTable oder Stationsnamen im Umfeld
            matched_stops = []
            tt_m = re.search(rb"(FGRailroadTimeTable_[0-9]+)", ctx)
            if tt_m and tt_m.group(1).decode() in timetable_stops:
                matched_stops = timetable_stops[tt_m.group(1).decode()]
            if not matched_stops:
                tn_low = tname.lower().split()[0]
                if len(tn_low) >= 4:
                    matched_stops = [s["name"] for s in stations if tn_low in s["name"].lower()][:2]

            route_str = " → ".join(matched_stops[:3]) if len(matched_stops) >= 2 else (matched_stops[0] if matched_stops else "Fahrplan im Spiel")
            one_way_sec = 0
            round_sec = 0
            trip_est = ""
            if len(matched_stops) >= 2 and matched_stops[0] in station_name_to_xy and matched_stops[1] in station_name_to_xy:
                x1, y1 = station_name_to_xy[matched_stops[0]]
                x2, y2 = station_name_to_xy[matched_stops[1]]
                dist_m = math.hypot(x2 - x1, y2 - y1) * 1.35
                one_way_sec = max(15, int((dist_m / 21.0) + 27))
                round_sec = one_way_sec * 2
                trip_est = f"A→B ~{one_way_sec // 60}m {one_way_sec % 60:02d}s · Rundfahrt ~{round_sec // 60}m {round_sec % 60:02d}s"
            elif t_locos or t_wagons:
                trip_est = f"{t_locos} Lok · {t_wagons} Waggon(s)"

            # Durchsatz/min aus passenden Plattform-Flows ermitteln
            train_rate = 0.0
            for mat in train_materials:
                train_rate += max(item_load_rates.get(mat, 0.0), item_unload_rates.get(mat, 0.0))

            trains_list.append({
                "name": tname,
                "route": route_str,
                "tripEst": trip_est,
                "oneWaySec": one_way_sec,
                "roundTripSec": round_sec,
                "ratePerMin": round(train_rate, 1),
                "wagons": t_wagons,
                "locos": t_locos,
                "materials": train_materials,
                "wagonDetails": train_wagon_details,
                "status": "Autopilot aktiv" if self_driving else "Manuell / Pausiert",
                "ok": self_driving,
            })

    # 5d. Drohnenhäfen einzeln auslesen (Name, Material, Durchsatz/min, Flugzeit A->B & Rundflug)
    drone_in_pat = re.compile(rb"mLatestIncomingItemTransferRate\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    drone_out_pat = re.compile(rb"mLatestOutgoingItemTransferRate\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    drone_trip_pat = re.compile(rb"mLatestRoundTripTime\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)

    drone_ports_list = []
    drone_rate_total = 0.0
    drone_trips = []

    for dp_idx, dtm in enumerate(drone_trip_pat.finditer(raw), 1):
        trip_s = struct.unpack("<f", dtm.group(1))[0]
        if not math.isfinite(trip_s) or trip_s < 0 or trip_s > 7200:
            trip_s = 0.0
        ctx = raw[max(0, dtm.start() - 1500) : min(raw_len, dtm.end() + 1800)]
        in_r = 0.0
        out_r = 0.0
        im_in = drone_in_pat.search(ctx)
        if im_in:
            v = struct.unpack("<f", im_in.group(1))[0]
            if math.isfinite(v) and 0.0 < v < 50000.0:
                in_r = round(v, 1)
        im_out = drone_out_pat.search(ctx)
        if im_out:
            v = struct.unpack("<f", im_out.group(1))[0]
            if math.isfinite(v) and 0.0 < v < 50000.0:
                out_r = round(v, 1)
        dp_name = f"Drohnenhafen #{dp_idx}"
        sm_dp = station_prop_pat.search(ctx)
        if sm_dp:
            cand_dp = extract_fstring_from_textprop(ctx[sm_dp.end() : sm_dp.end() + 220])
            if cand_dp:
                dp_name = cand_dp
        dp_item = ""
        im_item = item_cls_pat.search(ctx)
        if im_item:
            dp_item = pretty_item_name(im_item.group(1).decode("ascii", errors="ignore"))
        rate_max = max(in_r, out_r)
        drone_rate_total += rate_max
        if trip_s > 5.0:
            drone_trips.append(round(trip_s))
        drone_ports_list.append({
            "name": dp_name,
            "item": dp_item,
            "inRate": in_r,
            "outRate": out_r,
            "ratePerMin": round(rate_max, 1),
            "tripSec": round(trip_s),
            "oneWaySec": round(trip_s / 2.0) if trip_s > 0 else 0,
        })

    if not drone_ports_list:
        for dm in drone_in_pat.finditer(raw):
            val = struct.unpack("<f", dm.group(1))[0]
            if math.isfinite(val) and 0.05 < val < 50000.0:
                drone_rate_total += val
        if drone_rate_total < 0.1:
            for dm in drone_out_pat.finditer(raw):
                val = struct.unpack("<f", dm.group(1))[0]
                if math.isfinite(val) and 0.05 < val < 50000.0:
                    drone_rate_total += val

    avg_drone_trip = round(sum(drone_trips) / len(drone_trips)) if drone_trips else 0

    # 5e. LKW-Stationen einzeln auslesen (Standort, Material, Durchsatz/min & geschätzte Fahrzeit A->B)
    truck_rate_pat = re.compile(rb"m(?:Latest|Smoothed)?(?:Transfer|Load|Unload)Rate\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    truck_stations_list = []
    truck_station_xy_list = []
    truck_rate_total = 0.0

    truck_insts = [inst for inst, cb in extra_buildings_map.items() if cb == b"Build_TruckStation_C"]
    for t_idx, t_inst in enumerate(truck_insts, 1):
        pos = actor_coords.get(t_inst)
        loc_str = format_coord_label(pos[0], pos[1]) if pos else "Map-weit"
        if pos:
            truck_station_xy_list.append(pos)
        t_short = t_inst.split(":PersistentLevel.")[-1] if ":PersistentLevel." in t_inst else t_inst
        t_short_b = t_short.encode("ascii", errors="ignore")
        t_rate = 0.0
        t_item = ""
        search_pos = body_start
        checked = 0
        while checked < 6:
            p = raw.find(t_short_b, search_pos)
            if p == -1:
                break
            checked += 1
            tblock = raw[max(0, p - 400) : min(raw_len, p + 3500)]
            if t_rate <= 0.0:
                rm_t = truck_rate_pat.search(tblock)
                if rm_t:
                    v = struct.unpack("<f", rm_t.group(1))[0]
                    if math.isfinite(v) and 0.05 < v < 50000.0:
                        t_rate = round(v, 1)
            if not t_item:
                im_t = item_cls_pat.search(tblock)
                if im_t:
                    t_item = pretty_item_name(im_t.group(1).decode("ascii", errors="ignore"))
            if t_rate > 0.0 and t_item:
                break
            search_pos = p + len(t_short_b)
        truck_rate_total += t_rate
        truck_stations_list.append({
            "name": f"LKW-Station #{t_idx}",
            "loc": loc_str,
            "item": t_item or "Leer / kein Material im Puffer",
            "ratePerMin": t_rate,
        })

    # Geschätzte A->B Fahrzeit zwischen LKW-Stationen (Ø 15 m/s + 12s Be-/Entladen)
    avg_truck_trip_sec = 0
    if len(truck_station_xy_list) >= 2:
        pair_times = []
        for i in range(len(truck_station_xy_list)):
            x1, y1 = truck_station_xy_list[i]
            best_d = None
            for j in range(len(truck_station_xy_list)):
                if i == j:
                    continue
                x2, y2 = truck_station_xy_list[j]
                d = math.hypot(x2 - x1, y2 - y1)
                if d > 30.0 and (best_d is None or d < best_d):
                    best_d = d
            if best_d is not None:
                one_way_s = int((best_d * 1.25 / 15.0) + 12)
                pair_times.append(one_way_s)
        if pair_times:
            avg_truck_trip_sec = round(sum(pair_times) / len(pair_times))

    # Logistik-Strombedarf (Bahnhöfe 50 MW, Plattformen 50 MW max, Loks 25-110 MW, Drohnenhäfen 100 MW, LKW-Stationen 20 MW)
    train_power_curr = (train_station_count * 50.0) + (locomotive_count * 55.0)
    train_power_max = (train_station_count * 50.0) + ((solid_platform_count + liquid_platform_count) * 50.0) + (locomotive_count * 110.0)
    drone_power_mw = drone_port_count * 100.0
    truck_power_mw = truck_station_count * 20.0

    total_curr_power_mw += train_power_curr + drone_power_mw + truck_power_mw
    total_max_power_mw += train_power_max + drone_power_mw + truck_power_mw

    # 1c. Akku-Ladestand (Build_PowerStorageMk1_C -> mPowerStore, 100 MWh je Akku)
    pstore_pat = re.compile(rb"mPowerStore\x00\x0e\x00\x00\x00FloatProperty\x00(?:\x04\x00\x00\x00\x00\x00\x00\x00|\x00\x00\x00\x00\x04\x00\x00\x00)\x00(.{4})", re.DOTALL)
    storage_stored_mwh = 0.0
    storage_measured = 0
    if storage_power_count > 0:
        for psm in pstore_pat.finditer(raw):
            v_mwh = struct.unpack("<f", psm.group(1))[0]
            if math.isfinite(v_mwh) and 0.0 <= v_mwh <= 105.0:
                storage_stored_mwh += min(100.0, v_mwh)
                storage_measured += 1
        # Falls einige Akkus exakt 0.0 (Standardwert, wird im UE5-Save oft weggelassen) oder > gemessen sind:
        if storage_measured > storage_power_count:
            storage_stored_mwh = (storage_stored_mwh / storage_measured) * storage_power_count
    storage_total_mwh = storage_power_count * 100
    storage_charge_pct = round((storage_stored_mwh / storage_total_mwh) * 100) if storage_total_mwh > 0 else 0
    if storage_power_count == 0:
        storage_status = "Kein Akku"
    elif storage_charge_pct >= 99:
        storage_status = "Voll (100%)"
    elif storage_charge_pct <= 1:
        storage_status = "Leer (0%)"
    elif total_curr_power_mw > total_mw and total_mw > 0:
        storage_status = f"Entlädt ({storage_charge_pct}%)"
    else:
        storage_status = f"Lädt ({storage_charge_pct}%)"

    # 1c2. Biomasse-Vorrat & Restlaufzeit (direkt in Brennern + optional Reserve in Lagercontainern/Förderband)
    BIOMASS_FUEL_MJ = {
        "Desc_Leaves_C": ("Blätter", 15.0),
        "Desc_Mycelia_C": ("Myzel", 20.0),
        "Desc_FlowerPetals_C": ("Blütenblätter", 100.0),
        "Desc_Wood_C": ("Holz", 100.0),
        "Desc_GenericBiomass_C": ("Biomasse", 180.0),
        "Desc_Biofuel_C": ("Fester Biotreibstoff", 450.0),
        "Desc_PackagedBiofuel_C": ("Verpackter Biotreibstoff", 750.0),
    }
    RESERVE_BIOMASS_CLASSES = {"Desc_GenericBiomass_C", "Desc_Biofuel_C", "Desc_PackagedBiofuel_C"}
    total_bio_burners = bio_count + hub_bio_count
    biomass_fuel_info = {
        "hasBurners": total_bio_burners > 0,
        "burnerCount": total_bio_burners,
        "emptyBurners": 0,
        "inBurnersItems": 0,
        "inBurnersLabel": "Biomasse",
        "inBurnersMinutes": 0,
        "firstEmptyMinutes": 0,
        "reserveItems": 0,
        "reserveMinutes": 0,
        "totalMinutes": 0,
        "standby": False,
        "status": "ok",
    }
    if total_bio_burners > 0:
        inv_stack_pat = re.compile(rb"mInventoryStacks\x00\x0e\x00\x00\x00ArrayProperty\x00")
        item_num_pat = re.compile(
            rb"(Desc_[A-Za-z0-9_]+_C)\x00.{0,120}?NumItems\x00\x0c\x00\x00\x00IntProperty\x00.{9}(.{4})",
            re.DOTALL,
        )
        burner_fuel_mj_list = []
        burner_fuel_counts = Counter()
        empty_bio_burners = 0
        reserve_bio_items = 0
        reserve_bio_mj = 0.0

        for im in inv_stack_pat.finditer(raw, body_start):
            tail_end = raw.find(b"mAllowedItemDescriptors\x00", im.end(), min(raw_len, im.end() + 12000))
            if tail_end == -1:
                tail_end = min(raw_len, im.end() + 4000)
            after_inv = raw[tail_end : min(raw_len, tail_end + 800)]
            is_gen_fuel_inv = b"mDynamicProductionCapacity\x00" in after_inv
            inv_blk = raw[im.end() : tail_end]

            if is_gen_fuel_inv:
                pairs = item_num_pat.findall(inv_blk)
                found_bio = False
                b_mj = 0.0
                for ic_b, num_b in pairs:
                    ic = ic_b.decode("ascii", "ignore")
                    qty = struct.unpack("<i", num_b)[0]
                    if ic in BIOMASS_FUEL_MJ and 0 < qty <= 5000:
                        lbl, mj_u = BIOMASS_FUEL_MJ[ic]
                        burner_fuel_counts[lbl] += qty
                        b_mj += qty * mj_u
                        found_bio = True
                if found_bio:
                    burner_fuel_mj_list.append(b_mj)
                elif not pairs or all(struct.unpack("<i", n)[0] <= 0 for _, n in pairs):
                    # Nur als leeren Biomasse-Brenner zählen wenn keine Kohle/Atom-Kraftwerke dominieren
                    if coal_count == 0 and nuke_count == 0:
                        empty_bio_burners += 1
            elif storage_container_count > 0:
                # Lagercontainer-Reserve (Biomasse / Fester Biotreibstoff fürs Förderband), keine Spielertasche
                prev_ctx = raw[max(0, im.start() - 350) : im.start()]
                if b"Char_Player" not in prev_ctx and b"mEquipment" not in prev_ctx and b"mBeltSlot" not in prev_ctx:
                    for ic_b, num_b in item_num_pat.findall(inv_blk):
                        ic = ic_b.decode("ascii", "ignore")
                        if ic in RESERVE_BIOMASS_CLASSES:
                            qty = struct.unpack("<i", num_b)[0]
                            if 0 < qty <= 50000:
                                _, mj_u = BIOMASS_FUEL_MJ[ic]
                                reserve_bio_items += qty
                                reserve_bio_mj += qty * mj_u

        # Falls aktive Biomasse-Brenner weniger Stacks haben als gezählte Brenner: Rest als leer markieren (ohne unverbundene HUB-Brenner!)
        fueled_total_known = bio_fueled_cnt + hub_bio_fueled_cnt
        empty_bio_burners = max(0, total_bio_burners - max(len(burner_fuel_mj_list), fueled_total_known))

        non_bio_mw = sum(fuel_mw.values()) + apa_mw + geo_mw + coal_mw + nuke_mw
        bio_cap_mw = bio_mw + hub_bio_mw
        bio_is_standby = non_bio_mw > 0 and non_bio_mw >= total_curr_power_mw
        if total_curr_power_mw > 0:
            bio_load_mw = max(1.0, min(bio_cap_mw, max(0.0, total_curr_power_mw - non_bio_mw)))
        else:
            bio_load_mw = max(1.0, bio_cap_mw * 0.5)

        active_mj_sum = sum(bio_active_fuel_mj.values())
        in_burners_mj = sum(burner_fuel_mj_list) + active_mj_sum
        in_burners_items = sum(burner_fuel_counts.values())
        top_bio_label = burner_fuel_counts.most_common(1)[0][0] if burner_fuel_counts else "Biomasse"
        in_burners_min = round(in_burners_mj / bio_load_mw / 60.0) if in_burners_mj > 0 else 0
        if empty_bio_burners > 0 and in_burners_items == 0:
            first_empty_min = 0
        elif burner_fuel_mj_list:
            per_burner_mw = bio_load_mw / max(1, len(burner_fuel_mj_list))
            min_mj = min(burner_fuel_mj_list) + (active_mj_sum / max(1, len(burner_fuel_mj_list)))
            first_empty_min = round(min_mj / max(0.5, per_burner_mw) / 60.0)
        else:
            first_empty_min = in_burners_min

        reserve_min = round(reserve_bio_mj / bio_load_mw / 60.0) if reserve_bio_mj > 0 else 0
        total_min = in_burners_min + reserve_min

        if bio_is_standby:
            bio_status = "standby"
        elif in_burners_items == 0 or (reserve_bio_items == 0 and first_empty_min <= 10) or total_min <= 10:
            bio_status = "crit"
        elif (reserve_bio_items == 0 and first_empty_min <= 25) or total_min <= 30:
            bio_status = "warn"
        else:
            bio_status = "ok"

        biomass_fuel_info = {
            "hasBurners": True,
            "burnerCount": total_bio_burners,
            "emptyBurners": empty_bio_burners,
            "inBurnersItems": in_burners_items,
            "inBurnersLabel": top_bio_label,
            "inBurnersMinutes": in_burners_min,
            "firstEmptyMinutes": first_empty_min,
            "reserveItems": reserve_bio_items,
            "reserveMinutes": reserve_min,
            "totalMinutes": total_min,
            "standby": bio_is_standby,
            "status": bio_status,
        }

    # 1d. Stromnetz-Frühwarnsystem (Öl-Extraktoren, Treibstoff-Kette, Biomasse-Vorrat, leere Generatoren, Überlast)
    FUEL_CHAIN_RECIPES = {
        "Recipe_LiquidFuel_C",
        "Recipe_ResidualFuel_C",
        "Recipe_Alternate_HeavyOilResidue_C",
        "Recipe_Alternate_DilutedFuel_C",
        "Recipe_LiquidTurboFuel_C",
        "Recipe_Alternate_TurboHeavyFuel_C",
        "Recipe_Alternate_TurboBlendFuel_C",
        "Recipe_RocketFuel_C",
        "Recipe_Alternate_RocketFuel_Nitro_C",
        "Recipe_IonizedFuel_C",
    }
    oil_pump_offline = sum(1 for m in miners_list if m.get("type") == "Öl-Extraktor" and not m.get("ok", True))
    fuel_chain_offline = 0
    for rec, _ik, _pot, _b, _eff, is_p, is_sw_off, has_ce, _low, _idle, _mc in raw_machines:
        if rec in FUEL_CHAIN_RECIPES and (not is_sw_off) and (is_p or has_ce):
            fuel_chain_offline += 1
    water_pump_offline = sum(
        info["cnt"]
        for (_loc, blbl), info in extra_faults.items()
        if blbl in ("Wasser-Extraktor", "Pipeline-Pumpe Mk.1", "Pipeline-Pumpe Mk.2")
    )

    power_warn_level = "ok"
    power_warn_text = "⚡ Stromnetz stabil, genug Saft für Kaffee & Mega-Fabriken!"
    if oil_pump_offline > 0:
        power_warn_level = "crit"
        power_warn_text = f"🚨 ÖL-ALARM! {oil_pump_offline}× Öl-Extraktor ohne Strom/Rohr, Kraftwerk droht leerzulaufen!"
    elif fuel_chain_offline > 0 and sum(fuel_counts.values()) > 0:
        power_warn_level = "crit"
        power_warn_text = f"🚨 TREIBSTOFF-KETTE UNTERBROCHEN! {fuel_chain_offline}× Raffinerie/Mixer ausgefallen, Blackout-Gefahr!"
    elif idle_gens > 0:
        power_warn_level = "crit"
        power_warn_text = f"🚨 KRAFTWERK TROCKEN! {idle_gens}× Treibstoff-Generator ohne Brennstoff, Öl-/Rohrleitung prüfen!"
    elif total_mw > 0 and total_curr_power_mw > total_mw:
        power_warn_level = "crit"
        power_warn_text = "🚨 ÜBERLAST! Verbrauch höher als Kapazität, Akkus übernehmen, sonst fliegt die Sicherung!"
    elif biomass_fuel_info["hasBurners"] and biomass_fuel_info["status"] == "crit":
        power_warn_level = "crit"
        b_min = biomass_fuel_info["totalMinutes"] if biomass_fuel_info["reserveItems"] > 0 else biomass_fuel_info["firstEmptyMinutes"]
        if biomass_fuel_info["inBurnersItems"] == 0:
            power_warn_text = "🚨 BIOMASSE LEER! Biomasse-Brenner haben kein Material mehr, sofort nachlegen!"
        else:
            power_warn_text = f"🚨 BIOMASSE FAST LEER! Noch ca. {b_min} Min. ({biomass_fuel_info['inBurnersItems']}× {biomass_fuel_info['inBurnersLabel']}), bald neues Material holen!"
    elif biomass_fuel_info["hasBurners"] and biomass_fuel_info["status"] == "warn":
        power_warn_level = "warn"
        b_min = biomass_fuel_info["totalMinutes"] if biomass_fuel_info["reserveItems"] > 0 else biomass_fuel_info["firstEmptyMinutes"]
        power_warn_text = f"⚠ Biomasse-Vorrat niedrig: noch ca. {b_min} Min. ({biomass_fuel_info['inBurnersItems']}× {biomass_fuel_info['inBurnersLabel']}), bald Nachschub sammeln!"
    elif water_pump_offline > 0 and (coal_count > 0 or nuke_count > 0):
        power_warn_level = "warn"
        power_warn_text = f"⚠ WASSER-WARNUNG! {water_pump_offline}× Wasser-Extraktor/Pumpe ohne Anschluss, Kraftwerke im Blick behalten!"
    elif total_mw > 0 and total_max_power_mw > total_mw:
        over_mw = round(total_max_power_mw - total_mw, 1)
        power_warn_level = "warn"
        power_warn_text = f"⚠ Max.-Verbrauch ({round(total_max_power_mw, 1)} MW) über Limit (+{over_mw} MW): unbedingt mehr Strom hinzufügen, sonst fliegt die Sicherung!"
    elif total_mw > 0 and (total_curr_power_mw / total_mw) >= 0.80:
        curr_pct = round((total_curr_power_mw / total_mw) * 100)
        free_mw = round(max(0.0, total_mw - total_curr_power_mw), 1)
        power_warn_level = "warn"
        power_warn_text = f"⚡ Stromnetz bei {curr_pct}% Auslastung (nur noch {free_mw} MW frei): bald mehr Strom hinzufügen!"
    elif total_mw > 0 and (total_max_power_mw / total_mw) >= 0.75:
        max_pct = round((total_max_power_mw / total_mw) * 100)
        free_max_mw = round(max(0.0, total_mw - total_max_power_mw), 1)
        power_warn_level = "warn"
        power_warn_text = f"⚡ Strom-Reserve knapp ({max_pct}% Max.-Verbrauch, nur noch {free_max_mw} MW Puffer): bald mehr Strom hinzufügen!"
    elif total_mw >= 50000:
        power_warn_level = "ok"
        power_warn_text = "⚡ Mega-Stromnetz! Deine Sicherung langweilt sich, genug Power für ganze Kontinente!"

    power_data = {
        "baseMW": round(base_mw),
        "boostPercent": boost_pct,
        "totalMW": total_mw,
        "currentUsageMW": round(total_curr_power_mw, 1),
        "maxUsageMW": round(total_max_power_mw, 1),
        "storageCount": storage_power_count,
        "storagePerUnitMWh": 100,
        "storageMWh": storage_total_mwh,
        "storageStoredMWh": round(storage_stored_mwh, 1),
        "storageChargePct": storage_charge_pct,
        "storageStatus": storage_status,
        "warningLevel": power_warn_level,
        "warningText": power_warn_text,
        "biomassFuel": biomass_fuel_info,
        "sources": sources,
    }

    detected_cargo = [name for name, _ in cargo_items_counter.most_common(12)]
    train_count_final = len(trains_list) if trains_list else (max(1, locomotive_count) if locomotive_count > 0 else 0)
    throughput_display = round(max(total_load_rate, total_unload_rate), 1)

    logistics_data = {
        "trains": train_count_final,
        "trainList": trains_list,
        "locomotives": locomotive_count,
        "wagons": wagon_count,
        "wagonList": wagons_list[:24],
        "stations": max(train_station_count, len(stations)),
        "solidPlatforms": solid_platform_count,
        "liquidPlatforms": liquid_platform_count,
        "loadRatePerMin": round(total_load_rate, 1),
        "unloadRatePerMin": round(total_unload_rate, 1),
        "activeLoadPlatforms": active_load_platforms,
        "activeUnloadPlatforms": active_unload_platforms,
        "throughputPerMin": throughput_display,
        "trainPowerMW": round(train_power_curr),
        "trainMaxPowerMW": round(train_power_max),
        "cargoItems": detected_cargo,
        "platformFlows": platform_flows[:15],
        "dronePorts": drone_port_count,
        "drones": drone_count,
        "droneRatePerMin": round(drone_rate_total, 1),
        "avgDroneTripSec": avg_drone_trip,
        "dronePortList": drone_ports_list[:20],
        "dronePowerMW": round(drone_power_mw),
        "truckStations": truck_station_count,
        "truckStationList": truck_stations_list[:20],
        "truckRatePerMin": round(truck_rate_total, 1),
        "avgTruckTripSec": avg_truck_trip_sec,
        "tractors": tractor_count,
        "trucks": truck_count,
        "explorers": explorer_count,
        "truckPowerMW": round(truck_power_mw),
    }

    # 5b. AWESOME-Schredder & druckbare Coupons (ResourceSinkSubsystem)
    sink_count = sum(1 for cls_b in extra_buildings_map.values() if cls_b == b"Build_ResourceSink_C")
    sink_coupons = 0
    sink_points_std = 0
    sink_points_dna = 0
    sink_level_std = 0
    sink_level_dna = 0
    sink_ppm = 0
    sink_next_pct = 0
    sink_next_rem = 1000

    sink_anchor = raw.find(b"mCurrentPointLevels\x00")
    if sink_anchor != -1:
        sblk = raw[max(0, sink_anchor - 500) : min(raw_len, sink_anchor + 2500)]
        # Druckbare Coupons (mNumResourceSinkCoupons -> IntProperty)
        cm = re.search(rb"mNumResourceSinkCoupons\x00\x0c\x00\x00\x00IntProperty\x00.{9}(.{4})", sblk, re.DOTALL)
        if cm:
            val_c = struct.unpack("<i", cm.group(1))[0]
            if 0 <= val_c <= 100000:
                sink_coupons = val_c
        # Gesamtpunkte Standard & DNA (mTotalPoints -> ArrayProperty Int64Property)
        tm = re.search(rb"mTotalPoints\x00\x0e\x00\x00\x00ArrayProperty\x00.{8}.{4}Int64Property\x00\x00(.{4})", sblk, re.DOTALL)
        if tm:
            arr_cnt = struct.unpack("<i", tm.group(1))[0]
            arr_pos = tm.end()
            if 1 <= arr_cnt <= 4 and arr_pos + arr_cnt * 8 <= len(sblk):
                pts = struct.unpack_from(f"<{arr_cnt}q", sblk, arr_pos)
                sink_points_std = max(0, pts[0])
                if arr_cnt >= 2:
                    sink_points_dna = max(0, pts[1])
        # Aktuelle Coupon-Stufen (mCurrentPointLevels -> ArrayProperty IntProperty)
        lm = re.search(rb"mCurrentPointLevels\x00\x0e\x00\x00\x00ArrayProperty\x00.{8}.{4}IntProperty\x00\x00(.{4})", sblk, re.DOTALL)
        if lm:
            lvl_cnt = struct.unpack("<i", lm.group(1))[0]
            lvl_pos = lm.end()
            if 1 <= lvl_cnt <= 4 and lvl_pos + lvl_cnt * 4 <= len(sblk):
                lvls = struct.unpack_from(f"<{lvl_cnt}i", sblk, lvl_pos)
                sink_level_std = max(0, lvls[0])
                if lvl_cnt >= 2:
                    sink_level_dna = max(0, lvls[1])
        # Punkte pro Minute aus mGlobalPointHistoryValues -> Values (ArrayProperty IntProperty)
        hist_ppm_vals = []
        for vm in re.finditer(rb"Values\x00\x0e\x00\x00\x00ArrayProperty\x00.{8}.{4}IntProperty\x00\x00(.{4})", sblk, re.DOTALL):
            vcnt = struct.unpack("<i", vm.group(1))[0]
            vpos = vm.end()
            if 1 <= vcnt <= 20 and vpos + vcnt * 4 <= len(sblk):
                vals = struct.unpack_from(f"<{vcnt}i", sblk, vpos)
                # Letzter gültiger Wert (meist letzter Eintrag im 10-Minuten-Verlauf)
                last_v = vals[-1] if vals[-1] > 0 else (max(vals) if any(x > 0 for x in vals) else 0)
                hist_ppm_vals.append(max(0, last_v))
        if hist_ppm_vals:
            sink_ppm = sum(hist_ppm_vals[:2])

        # Fortschritt bis zum nächsten Standard-Coupon berechnen (Satisfactory 1.0/1.1 Formel)
        if sink_level_std <= 5000:
            cum_prev = sum(1000 if i < 3 else (250 * ((i // 3) ** 2) + 1000) for i in range(sink_level_std))
            curr_cost = 1000 if sink_level_std < 3 else (250 * ((sink_level_std // 3) ** 2) + 1000)
            in_curr = max(0, sink_points_std - cum_prev)
            if curr_cost > 0:
                sink_next_pct = min(99, max(0, round((in_curr / curr_cost) * 100)))
                sink_next_rem = max(0, curr_cost - in_curr)

    sink_data = {
        "sinkCount": sink_count,
        "coupons": sink_coupons,
        "totalPoints": sink_points_std + sink_points_dna,
        "totalPointsStd": sink_points_std,
        "totalPointsDna": sink_points_dna,
        "levelStd": sink_level_std,
        "levelDna": sink_level_dna,
        "pointsPerMin": sink_ppm,
        "nextCouponPct": sink_next_pct,
        "nextCouponRemaining": sink_next_rem,
    }

    # 5c. Lagercontainer & Vorrat (inkl. Füllstand, Netto-Zulauf & Restzeit bis voll, ohne Schredder-Ausschuss)
    # Prüfen, welche Lagercontainer direkt an einen AWESOME-Schredder (Build_ResourceSink_C) angeschlossen sind:
    sink_connected_containers = set()
    if sink_count > 0 and storage_container_count > 0:
        # Wenn ein Förderband-Block sowohl einen StorageContainer-Output als auch Build_ResourceSink_C referenziert
        for sm_belt in re.finditer(rb"Build_ResourceSink_C_[0-9]+\.[A-Za-z0-9_]+", raw[body_start:]):
            p_abs = body_start + sm_belt.start()
            belt_ctx = raw[max(body_start, p_abs - 400) : min(raw_len, p_abs + 400)]
            for sc_m in re.finditer(rb"(Build_StorageContainerMk[12]_C_[0-9]+)\.Output", belt_ctx):
                sink_connected_containers.add(sc_m.group(1).decode("ascii", "ignore"))

    # Netto-Überschuss (actualOutput - used) pro Basis-Item aus productions berechnen
    net_surplus_by_item = defaultdict(float)
    for pr in productions:
        b_name = base_item_name(pr.get("item", ""))
        if b_name:
            net_surplus_by_item[b_name] += float(pr.get("actualOutput", 0.0)) - float(pr.get("used", 0.0))

    # Alle StorageContainer-Inventare (24 Slots = Mk.1, 48 Slots = Mk.2) auslesen (UE5.2 + UE5.3 kompatibel)
    arb_slot_pat = re.compile(
        rb"mArbitrarySlotSizes\x00\x0e\x00\x00\x00ArrayProperty\x00(?:\x01\x00\x00\x00\x0c\x00\x00\x00IntProperty\x00\x00\x00\x00\x00.{4}\x00|.{8}.{4}IntProperty\x00\x00)(.{4})",
        re.DOTALL,
    )
    inv_item_pat = re.compile(
        rb"(Desc_[A-Za-z0-9_]+_C)\x00.{0,120}?NumItems\x00\x0c\x00\x00\x00IntProperty\x00.{9}(.{4})",
        re.DOTALL,
    )

    # Liste aller StorageContainer-Instanzen in Reihenfolge ihres Auftretens im Save
    container_inst_order = []
    for cm_hdr in re.finditer(rb"PersistentLevel\.(Build_StorageContainerMk[12]_C_[0-9]+)\.StorageInventory\x00", raw[:max(1, body_start)]):
        cname = cm_hdr.group(1).decode("ascii", "ignore")
        if cname not in container_inst_order:
            container_inst_order.append(cname)

    storage_by_item = {}  # item_label -> {stored, maxCap, mk1, mk2, cls}
    empty_containers = 0
    sink_excluded_containers = 0
    active_containers_counted = 0
    c_idx = 0

    for am in arb_slot_pat.finditer(raw, body_start):
        slots = struct.unpack("<i", am.group(1))[0]
        if slots not in (24, 48):
            continue
        c_inst = container_inst_order[c_idx] if c_idx < len(container_inst_order) else ""
        c_idx += 1
        if c_inst and c_inst in sink_connected_containers:
            sink_excluded_containers += 1
            continue

        istart = raw.rfind(b"mInventoryStacks\x00", max(body_start, am.start() - 48000), am.start())
        if istart == -1:
            continue
        iblk = raw[istart : am.start()]
        c_items = Counter()
        for ic_b, nb in inv_item_pat.findall(iblk):
            ic = ic_b.decode("ascii", "ignore")
            qty = struct.unpack("<i", nb)[0]
            if 0 < qty <= 50000:
                c_items[ic] += qty

        active_containers_counted += 1
        if not c_items:
            empty_containers += 1
            continue

        # Hauptmaterial des Containers (meist 1 Item-Typ pro Container)
        for ic, qty in c_items.items():
            lbl = ITEM_LABELS.get(ic, ic.replace("Desc_", "").replace("_C", ""))
            stack_sz = ITEM_STACK_SIZES.get(ic, 100)
            entry = storage_by_item.setdefault(lbl, {"item": lbl, "cls": ic, "stored": 0, "maxCapacity": 0, "mk1": 0, "mk2": 0, "stackSize": stack_sz})
            entry["stored"] += qty
        # Kapazität dem Hauptmaterial des Containers zuordnen
        main_ic = c_items.most_common(1)[0][0]
        main_lbl = ITEM_LABELS.get(main_ic, main_ic.replace("Desc_", "").replace("_C", ""))
        main_stack = ITEM_STACK_SIZES.get(main_ic, 100)
        storage_by_item[main_lbl]["maxCapacity"] += slots * main_stack
        if slots == 48:
            storage_by_item[main_lbl]["mk2"] += 1
        else:
            storage_by_item[main_lbl]["mk1"] += 1

    storage_items_list = []
    full_count = 0
    total_stored_items = 0
    for lbl, e in storage_by_item.items():
        stored = e["stored"]
        max_cap = max(stored, e["maxCapacity"]) if e["maxCapacity"] > 0 else max(stored, 24 * e["stackSize"])
        fill_pct = round((stored / max_cap) * 100.0, 1) if max_cap > 0 else 0.0
        b_name = base_item_name(lbl)
        net_rate = round(net_surplus_by_item.get(b_name, net_surplus_by_item.get(lbl, 0.0)), 1)
        remaining = max(0, max_cap - stored)
        min_to_full = None
        min_to_empty = None
        if fill_pct >= 99.5 or remaining == 0:
            status = "full"
            min_to_full = 0
            full_count += 1
        elif net_rate > 0.05:
            min_to_full = round(remaining / net_rate)
            status = "almost_full" if fill_pct >= 85.0 else "filling"
            if fill_pct >= 90.0:
                full_count += 1
        elif net_rate < -0.05:
            min_to_empty = round(stored / abs(net_rate))
            status = "draining"
        else:
            status = "almost_full" if fill_pct >= 90.0 else "idle"
            if fill_pct >= 90.0:
                full_count += 1

        total_stored_items += stored
        storage_items_list.append({
            "item": lbl,
            "stored": stored,
            "maxCapacity": max_cap,
            "fillPct": fill_pct,
            "mk1": e["mk1"],
            "mk2": e["mk2"],
            "stackSize": e["stackSize"],
            "netRate": net_rate,
            "minutesToFull": min_to_full,
            "minutesToEmpty": min_to_empty,
            "status": status,
        })

    storage_items_list.sort(key=lambda x: (-x["fillPct"], -x["stored"], x["item"]))
    storage_data = {
        "totalContainers": active_containers_counted,
        "emptyContainers": empty_containers,
        "sinkExcludedContainers": sink_excluded_containers,
        "totalStoredItems": total_stored_items,
        "fullOrAlmostFull": full_count,
        "items": storage_items_list,
    }

    # 5d. Fabrik-Karte (Koordinaten aller wichtigen Gebäude inkl. Störungs-Status)
    map_items = []
    for hx, hy in hub_coords:
        map_items.append({"x": round(hx), "y": round(hy), "cat": "hub", "label": "HUB", "detail": "Start-Basis / HUB", "ok": True})
    for g_inst, g_cls in gens.items():
        if g_cls == b"Build_GeneratorIntegratedBiomass_C" and g_inst not in hub_bio_paths:
            continue
        if g_inst in actor_coords:
            gx, gy = actor_coords[g_inst]
            g_lbl = gen_classes.get(g_cls, ("Generator", 0))[0]
            g_ok = True
            if g_cls in (b"Build_GeneratorBiomass_C", b"Build_GeneratorBiomass_Automated_C", b"Build_GeneratorIntegratedBiomass_C"):
                g_ok = g_inst in bio_fueled_paths
            map_items.append({"x": round(gx), "y": round(gy), "cat": "power", "label": g_lbl, "detail": "Aktiv" if g_ok else "Leer / ohne Brennstoff", "ok": g_ok})
    for m_inst, m_type in miner_map.items():
        if m_inst in actor_coords:
            mx, my = actor_coords[m_inst]
            m_short = short_actor(m_inst)
            m_sw_off = (m_short in switched_off_circuit_actors) or (m_short in paused_short_actors)
            m_ok = m_sw_off or (m_short not in unpowered_circuit_actors)
            map_items.append({
                "x": round(mx), "y": round(my), "cat": "miner", "label": m_type,
                "detail": "Ausgeschaltet (Schalter / Standby)" if m_sw_off else "Ressourcen-Abbau",
                "ok": m_ok, "off": m_sw_off,
            })
    for c_inst, c_lbl in container_map.items():
        if c_inst in actor_coords:
            cx, cy = actor_coords[c_inst]
            c_short = c_inst.split(":PersistentLevel.")[-1] if ":PersistentLevel." in c_inst else c_inst
            is_sink_c = c_short in sink_connected_containers
            map_items.append({"x": round(cx), "y": round(cy), "cat": "storage", "label": c_lbl, "detail": "Schredder-Puffer" if is_sink_c else "Lagercontainer", "ok": True})
    for cd_inst, cd_xy in cloud_depot_map.items():
        if cd_xy:
            map_items.append({"x": round(cd_xy[0]), "y": round(cd_xy[1]), "cat": "storage", "label": "Cloud-Depot", "detail": "Dimensionsdepot-Uploader", "ok": True})
    for st_inst, st_xy in station_coords.items():
        map_items.append({"x": round(st_xy[0]), "y": round(st_xy[1]), "cat": "logistics", "label": "Bahnhof", "detail": "Zug-Station", "ok": True})
    for d_inst, d_lbl in drone_station_map.items():
        if d_inst in actor_coords:
            dx, dy = actor_coords[d_inst]
            map_items.append({"x": round(dx), "y": round(dy), "cat": "logistics", "label": d_lbl, "detail": "Drohnen-Logistik", "ok": True})
    for t_inst, t_lbl in truck_station_map.items():
        if t_inst in actor_coords:
            tx, ty = actor_coords[t_inst]
            map_items.append({"x": round(tx), "y": round(ty), "cat": "logistics", "label": t_lbl, "detail": "LKW-Logistik", "ok": True})
    for e_inst, e_cls in extra_buildings_map.items():
        if e_cls == b"Build_ResourceSink_C" and e_inst in actor_coords:
            sx, sy = actor_coords[e_inst]
            map_items.append({"x": round(sx), "y": round(sy), "cat": "sink", "label": "AWESOME-Schredder", "detail": "Coupon-Schredder", "ok": True})
    for p_inst, p_mtype in built_prod_map.items():
        if p_inst in actor_coords:
            px, py = actor_coords[p_inst]
            p_short = short_actor(p_inst)
            p_off = (p_inst in paused_prod_insts) or (p_short in switched_off_circuit_actors)
            p_miss = [] if p_off else get_missing_connections(p_inst, "", p_mtype)
            p_ok = p_off or (len(p_miss) == 0)
            map_items.append({
                "x": round(px),
                "y": round(py),
                "rot": actor_rot.get(p_inst, 0),
                "cat": "prod",
                "label": p_mtype,
                "detail": "Ausgeschaltet (Schalter / Standby)" if p_off else ("OK" if p_ok else ("Fehlt: " + ", ".join(p_miss[:2]))),
                "ok": p_ok,
                "off": p_off,
            })
    # Live-Positionen von Zügen, Drohnen & LKWs auf der Karte
    for v_inst, v_xy in actor_coords.items():
        if ":PersistentLevel.BP_Locomotive_C_" in v_inst:
            map_items.append({"x": round(v_xy[0]), "y": round(v_xy[1]), "rot": actor_rot.get(v_inst, 0), "cat": "logistics", "label": "Lokomotive (Zug)", "detail": "Aktive Zug-Position", "ok": True})
        elif ":PersistentLevel.BP_DroneTransport_C_" in v_inst:
            map_items.append({"x": round(v_xy[0]), "y": round(v_xy[1]), "rot": actor_rot.get(v_inst, 0), "cat": "logistics", "label": "Drohne", "detail": "Aktive Drohnen-Position", "ok": True})
        elif ":PersistentLevel.BP_Truck_C_" in v_inst or ":PersistentLevel.BP_Tractor_C_" in v_inst:
            map_items.append({"x": round(v_xy[0]), "y": round(v_xy[1]), "rot": actor_rot.get(v_inst, 0), "cat": "logistics", "label": "LKW / Traktor", "detail": "Fahrzeug-Position", "ok": True})
    if len(map_items) > 4000:
        map_items = map_items[:4000]

    # Fundamente & Rampen aus LightweightBuildableSubsystem (Satisfactory 1.0/1.1) inkl. exakter Rotation!
    if len(foundation_coords) < 6000:
        scale_one = struct.pack("<ddd", 1.0, 1.0, 1.0)
        lw_fnd_pat = re.compile(rb"/Game/FactoryGame/Buildable/Building/Foundation/[^\x00]+?Recipe_(?:Foundation|Ramp)_[A-Za-z0-9_]+\.Recipe_[A-Za-z0-9_]+_C\x00")
        for fm in lw_fnd_pat.finditer(raw):
            win_start = max(0, fm.start() - 340)
            s_idx = raw.rfind(scale_one, win_start, fm.start())
            if s_idx == -1 or s_idx < 56:
                continue
            pos_tf = s_idx - 56
            try:
                qx, qy, qz, qw, x_cm, y_cm, z_cm = struct.unpack_from("<ddddddd", raw, pos_tf)
                qlen = qx * qx + qy * qy + qz * qz + qw * qw
                if (
                    0.95 <= qlen <= 1.05
                    and math.isfinite(x_cm) and math.isfinite(y_cm)
                    and abs(x_cm) < 600_000.0 and abs(y_cm) < 600_000.0
                    and (abs(x_cm) > 10.0 or abs(y_cm) > 10.0)
                ):
                    yaw_d = round(math.degrees(math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))))
                    foundation_coords.append([round(x_cm / 100.0), round(y_cm / 100.0), yaw_d])
                    if len(foundation_coords) >= 6000:
                        break
            except Exception:
                pass

    # Stromleitungen (PowerLines) & Zugschienen (RailroadTracks) als Verbindungslinien für die Fabrik-Karte
    short_coords = {}
    for full_p, xy in actor_coords.items():
        sh = full_p.split(":PersistentLevel.")[-1] if ":PersistentLevel." in full_p else full_p
        short_coords[sh] = xy
    map_lines = []
    seen_lines = set()
    pl_pair_pat = re.compile(
        rb"PersistentLevel\.([A-Za-z0-9_]+)\.PowerConnection[0-9]*\x00.{1,100}?PersistentLevel\.([A-Za-z0-9_]+)\.PowerConnection[0-9]*\x00",
        re.DOTALL,
    )
    for plm in pl_pair_pat.finditer(raw, body_start):
        a = plm.group(1).decode("ascii", "ignore")
        b = plm.group(2).decode("ascii", "ignore")
        if a == b or a not in short_coords or b not in short_coords:
            continue
        key = ("p", a, b) if a < b else ("p", b, a)
        if key in seen_lines:
            continue
        seen_lines.add(key)
        x1, y1 = short_coords[a]
        x2, y2 = short_coords[b]
        if math.hypot(x2 - x1, y2 - y1) <= 250.0:
            map_lines.append([round(x1), round(y1), round(x2), round(y2), "p"])
            if len(map_lines) >= 2500:
                break

    # Zugschienen-Verbindungen (Build_RailroadTrack_C -> TrackConnection)
    rail_pair_pat = re.compile(
        rb"PersistentLevel\.(Build_RailroadTrack[A-Za-z0-9_]*)\.TrackConnection[0-9]*\x00.{1,140}?PersistentLevel\.(Build_RailroadTrack[A-Za-z0-9_]*)\.TrackConnection[0-9]*\x00",
        re.DOTALL,
    )
    rail_cnt = 0
    for rlm in rail_pair_pat.finditer(raw, body_start):
        a = rlm.group(1).decode("ascii", "ignore")
        b = rlm.group(2).decode("ascii", "ignore")
        if a == b or a not in short_coords or b not in short_coords:
            continue
        key = ("r", a, b) if a < b else ("r", b, a)
        if key in seen_lines:
            continue
        seen_lines.add(key)
        x1, y1 = short_coords[a]
        x2, y2 = short_coords[b]
        if math.hypot(x2 - x1, y2 - y1) <= 500.0:
            map_lines.append([round(x1), round(y1), round(x2), round(y2), "r"])
            rail_cnt += 1
            if rail_cnt >= 2500:
                break

    # LKW- & Traktor-Routen (BP_VehicleTargetPoint_C -> mNext)
    wp_next_pat = re.compile(
        rb"(BP_VehicleTargetPoint_C_[0-9]+).{1,340}?mNext\x00\x0f\x00\x00\x00ObjectProperty\x00.{10,130}?(BP_VehicleTargetPoint_C_[0-9]+)\x00",
        re.DOTALL,
    )
    truck_line_cnt = 0
    for wpm in wp_next_pat.finditer(raw, body_start):
        wa = wpm.group(1).decode("ascii", "ignore")
        wb = wpm.group(2).decode("ascii", "ignore")
        if wa == wb or wa not in short_coords or wb not in short_coords:
            continue
        key = ("t", wa, wb) if wa < wb else ("t", wb, wa)
        if key in seen_lines:
            continue
        seen_lines.add(key)
        x1, y1 = short_coords[wa]
        x2, y2 = short_coords[wb]
        dist = math.hypot(x2 - x1, y2 - y1)
        if 0.5 < dist <= 350.0:
            map_lines.append([round(x1), round(y1), round(x2), round(y2), "t"])
            truck_line_cnt += 1
            if truck_line_cnt >= 2500:
                break

    # Drohnen-Flugrouten (Build_DroneStation_C -> mPairedStation -> FGDroneStationInfo)
    ds_num_to_xy = {}
    for sh, xy in short_coords.items():
        if sh.startswith("Build_DroneStation_C_"):
            try:
                ds_num_to_xy[int(sh.rsplit("_", 1)[-1])] = xy
            except ValueError:
                pass

    def resolve_drone_info_xy(info_num: int):
        for delta in (2, -2, 1, -1, 0, 3, -3, 4, -4):
            cand = info_num + delta
            if cand in ds_num_to_xy:
                return ds_num_to_xy[cand]
        return None

    drone_pair_pat = re.compile(
        rb"(Build_DroneStation_C_([0-9]+)).{1,260}?mPairedStation\x00\x0f\x00\x00\x00ObjectProperty\x00.{10,130}?FGDroneStationInfo_([0-9]+)\x00",
        re.DOTALL,
    )
    for dpm in drone_pair_pat.finditer(raw, body_start):
        ds_inst = dpm.group(1).decode("ascii", "ignore")
        if ds_inst not in short_coords:
            continue
        xy1 = short_coords[ds_inst]
        xy2 = resolve_drone_info_xy(int(dpm.group(3)))
        if not xy2:
            continue
        p1 = (round(xy1[0]), round(xy1[1]))
        p2 = (round(xy2[0]), round(xy2[1]))
        if p1 == p2:
            continue
        key = ("d", p1, p2) if p1 < p2 else ("d", p2, p1)
        if key in seen_lines:
            continue
        seen_lines.add(key)
        map_lines.append([p1[0], p1[1], p2[0], p2[1], "d"])

    # Weltraumlift-Phase (GP_Project_Assembly_Phase_1..5) auslesen
    game_phase_num = 1
    gp_m = re.search(rb"mCurrentGamePhase\x00.{10,160}?GP_Project_Assembly_Phase_([0-9]+)", raw, re.DOTALL)
    if gp_m:
        try:
            game_phase_num = max(1, min(5, int(gp_m.group(1))))
        except ValueError:
            pass

    # 6. Persistenter Bau-Verlauf
    now_str = datetime.now().strftime("%H:%M:%S")
    changelog = list(previous_state.get("changelog", []))
    prev_save_key = previous_state.get("save_stem", "")
    curr_save_key = re.sub(r"_autosave_\d+$", "", file_path.stem, flags=re.IGNORECASE)
    same_world = (prev_save_key == curr_save_key) and bool(prev_save_key)

    prev_counts = previous_state.get("recipe_counts", {}) if same_world else {}
    prev_meta = previous_state.get("build_counts", {}) if same_world else {}
    prev_mw = previous_state.get("total_mw") if same_world else None

    curr_build_counts = {
        "miners": total_miners,
        "oil_pumps": oil_pump_count,
        "containers": storage_container_count,
        "stations": train_station_count,
        "drones": drone_port_count,
        "cloud_depots": len(cloud_depots),
        "hard_drives": drop_pod_opened,
    }

    if same_world:
        if prev_mw is not None and abs(total_mw - prev_mw) >= 15:
            diff_mw = total_mw - prev_mw
            sign = "+" if diff_mw > 0 else ""
            changelog.insert(0, {
                "time": f"Speicherstand {now_str}",
                "cat": "power",
                "title": f"⚡ Strom-Kapazität geändert: {sign}{diff_mw:,} MW (jetzt ~{total_mw:,} MW)".replace(",", "."),
                "loc": "Stromnetz",
                "approxPlayer": "Auto-Diff",
            })

        all_recs = set(prev_counts.keys()) | set(stats.keys())
        for rec_cls in sorted(all_recs):
            old_c = prev_counts.get(rec_cls, 0)
            new_c = stats[rec_cls]["total"] if rec_cls in stats else 0
            diff_c = new_c - old_c
            if diff_c != 0:
                if rec_cls in RECIPE_DB:
                    name, _, _, machine = RECIPE_DB[rec_cls]
                else:
                    name, _, _, machine = pretty_recipe_fallback(rec_cls, stats[rec_cls]["inst_sample"] if rec_cls in stats else "")
                sign = "+" if diff_c > 0 else ""
                changelog.insert(0, {
                    "time": f"Speicherstand {now_str}",
                    "cat": "prod",
                    "title": f"🏭 {sign}{diff_c}× {machine} ({name})",
                    "loc": file_path.name,
                    "approxPlayer": "Auto-Diff",
                })

        diff_labels = [
            ("miners", "⛏", "Miner", "prod"),
            ("oil_pumps", "🛢", "Öl-Extraktor", "prod"),
            ("containers", "📦", "Lagercontainer", "logistics"),
            ("cloud_depots", "☁", "Dimensionsdepot (Cloud)", "logistics"),
            ("stations", "🚉", "Bahnhof", "logistics"),
            ("drones", "🚁", "Drohnenhafen", "logistics"),
            ("hard_drives", "💾", "Festplatte (Drop Pod) abgeholt", "prod"),
        ]
        for k, icon, lbl, cat in diff_labels:
            d_val = curr_build_counts[k] - prev_meta.get(k, 0)
            if d_val != 0:
                sign = "+" if d_val > 0 else ""
                changelog.insert(0, {
                    "time": f"Speicherstand {now_str}",
                    "cat": cat,
                    "title": f"{icon} {sign}{d_val}× {lbl}",
                    "loc": file_path.name,
                    "approxPlayer": "Auto-Diff",
                })

    if not same_world or not changelog:
        active_m = sum(d["active"] for d in stats.values())
        changelog = [{
            "time": f"Geladen {now_str}",
            "cat": "prod",
            "title": f"💾 Spielstand geladen: {file_path.name} ({active_m} laufende / {len(built_prod_map)} gebaute Maschinen · {total_miners} Miner · {len(cloud_depots)} Cloud-Depots)",
            "loc": "Basis-Scan",
            "approxPlayer": "Watcher",
        }]

    changelog = changelog[:40]
    new_state = {
        "save_stem": curr_save_key,
        "recipe_counts": {k: v["total"] for k, v in stats.items()},
        "build_counts": curr_build_counts,
        "total_mw": total_mw,
        "changelog": changelog,
    }
    save_history_state(new_state)

    active_machines_total = sum(d["active"] for d in stats.values()) + sum(1 for m in miners_list if m.get("ok", True))
    built_machines_total = max(len(built_prod_map), sum(d["total"] for d in stats.values())) + len(miners_list)

    payload = {
        "meta": {
            "save_file": file_path.name,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "active_machines": active_machines_total,
            "built_machines": built_machines_total,
            "prod_power_mw": round(total_curr_power_mw, 1),
            "max_power_mw": round(total_max_power_mw, 1),
            "storage_containers": storage_container_count,
            "game_phase": game_phase_num,
        },
        "power": power_data,
        "switches": {
            "total": len(switches_list),
            "onCount": sum(1 for s in switches_list if s["on"]),
            "offCount": sum(1 for s in switches_list if not s["on"]),
            "standbyMachines": total_paused + paused_miners_count + paused_extra_count,
            "switchedOffMachines": total_switched_off + switched_off_miners_count + switched_off_extra_count,
            "list": switches_list[:60],
            "deactivated": deactivated_entries,
        },
        "sink": sink_data,
        "storage": storage_data,
        "mapItems": map_items,
        "mapLines": map_lines,
        "mapFoundations": foundation_coords,
        "productions": productions,
        "alerts": alerts,
        "nodes": nodes_list,
        "miners": miners_list,
        "hardDrives": hard_drives_data,
        "cloudDepots": cloud_depots,
        "stations": stations,
        "logistics": logistics_data,
        "changelog": changelog,
    }
    return payload, new_state


SCAN_STATE = {
    "last_file": None,
    "last_mtime": 0.0,
    "last_size": -1,
    "state": {},
    "last_payload": None,
}


def run_scan_sync(cfg: dict, force: bool = False, wait_sec: float = 0.0) -> tuple[bool, str, dict | None]:
    """Thread-sicherer, sofortiger Scan. Gibt direkt auch das fertige JSON-Payload zurück (kein 3x Klicken mehr)."""
    global ACTIVE_SAVE_PATH

    pinned = (cfg.get("selected_save") or "").strip()
    is_auto_mode = not (pinned and os.path.isfile(pinned))
    if not is_auto_mode:
        newest = Path(pinned)
    else:
        session_name = cfg.get("session_name", "")
        folders = resolve_savegame_folders(cfg)
        newest = find_newest_save(folders, session_name)

    if not newest:
        return False, "Kein Savegame gefunden", None

    # Wartezeit AUSSERHALB des Locks, damit manuelles Laden nie blockiert wird
    if wait_sec > 0 and not wait_until_file_stable(newest, wait_sec):
        return False, "Datei wird noch geschrieben", None

    with SCAN_LOCK:
        if not SCAN_STATE["state"]:
            SCAN_STATE["state"] = load_history_state()

        st = newest.stat()
        mtime = st.st_mtime
        fsize = st.st_size
        same_file = (SCAN_STATE["last_file"] is not None) and (str(newest.resolve()).lower() == str(SCAN_STATE["last_file"].resolve()).lower())
        same_mtime = abs(mtime - SCAN_STATE["last_mtime"]) < 0.001
        same_size = (fsize == SCAN_STATE["last_size"])
        if not force and same_file and same_mtime and same_size and SCAN_STATE["last_payload"]:
            return True, newest.name, SCAN_STATE["last_payload"]

        t0 = time.time()
        payload, new_state = parse_savegame(newest, SCAN_STATE["state"])
        payload["meta"]["is_auto_mode"] = is_auto_mode
        payload["meta"]["save_mtime"] = int(mtime * 1000)
        tmp_out = OUTPUT_JSON.with_suffix(".tmp")
        with open(tmp_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_out, OUTPUT_JSON)

        SCAN_STATE["last_file"] = newest
        SCAN_STATE["last_mtime"] = mtime
        SCAN_STATE["last_size"] = fsize
        SCAN_STATE["state"] = new_state
        SCAN_STATE["last_payload"] = payload
        ACTIVE_SAVE_PATH = str(newest.resolve())

        dt = time.time() - t0
        print(f"[OK] {newest.name} geladen ({dt:.1f}s) | {payload['meta']['active_machines']}/{payload['meta']['built_machines']} Maschinen | {payload['power']['totalMW']:,} MW".replace(",", "."))
        return True, newest.name, payload


class NoCacheHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith("/api/settings"):
            with CFG_LOCK:
                cfg = dict(CURRENT_CFG) if CURRENT_CFG else load_config()
            saves, folders = list_recent_saves(cfg)
            payload = {"config": cfg, "folders": folders, "saves": saves}
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path.startswith("/api/notes"):
            data = []
            if NOTES_JSON.exists():
                try:
                    data = json.loads(NOTES_JSON.read_text(encoding="utf-8"))
                except Exception:
                    data = []
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        clean_path = self.path.split("?")[0]
        if clean_path == "/map_data.json":
            if OUTPUT_JSON.exists():
                body = OUTPUT_JSON.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()
            return

        if clean_path in ("/", "/index.html"):
            if (BASE_DIR / "index.html").exists():
                self.path = "/index.html"
                return super().do_GET()
            bundled_html = BUNDLE_DIR / "index.html"
            if bundled_html.exists():
                body = bundled_html.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/shutdown"):
            client_ip = self.client_address[0] if self.client_address else ""
            is_local = client_ip in ("127.0.0.1", "::1", "localhost")
            if IS_SERVER_MODE and not is_local:
                body = json.dumps({"ok": False, "error": "Beenden ist im Server-Modus nur lokal erlaubt."}).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if self.path.startswith("/api/settings"):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(min(length, 50_000))
                incoming = json.loads(raw_body.decode("utf-8"))
                with CFG_LOCK:
                    cfg = dict(CURRENT_CFG) if CURRENT_CFG else load_config()
                if isinstance(incoming, dict):
                    for k in ("mode", "savegame_folder", "session_name", "poll_interval_seconds", "auto_detect_standard_paths"):
                        if k in incoming:
                            cfg[k] = incoming[k]
                save_config(cfg)
                _, _, live_payload = run_scan_sync(cfg, force=True, wait_sec=0.0)
                saves, folders = list_recent_saves(cfg)
                body = json.dumps({"ok": True, "config": cfg, "folders": folders, "saves": saves, "data": live_payload}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                body = json.dumps({"ok": False, "error": str(e)}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            return

        if self.path.startswith("/api/pick-folder"):
            if IS_SERVER_MODE:
                body = json.dumps({"ok": False, "error": "Ordnerdialog ist im Server-/Docker-Modus deaktiviert (Pfad bitte über docker-compose.yml mounten)."}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            with CFG_LOCK:
                cfg = dict(CURRENT_CFG) if CURRENT_CFG else load_config()
            chosen = pick_folder_native(cfg.get("savegame_folder", ""))
            live_payload = None
            if chosen:
                cfg["savegame_folder"] = chosen
                cfg["mode"] = "custom"
                cfg["selected_save"] = ""
                save_config(cfg)
                _, _, live_payload = run_scan_sync(cfg, force=True, wait_sec=0.0)
            saves, folders = list_recent_saves(cfg)
            body = json.dumps({"ok": bool(chosen), "path": chosen, "config": cfg, "folders": folders, "saves": saves, "data": live_payload}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path.startswith("/api/load-save"):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(min(length, 20_000))
                incoming = json.loads(raw_body.decode("utf-8"))
                sel_path = str(incoming.get("path", "")).strip() if isinstance(incoming, dict) else ""
                with CFG_LOCK:
                    cfg = dict(CURRENT_CFG) if CURRENT_CFG else load_config()
                if sel_path and os.path.isfile(sel_path):
                    cfg["selected_save"] = sel_path
                else:
                    cfg["selected_save"] = ""
                save_config(cfg)
                ok_scan, loaded_name, live_payload = run_scan_sync(cfg, force=True, wait_sec=0.0)
                saves, folders = list_recent_saves(cfg)
                body = json.dumps({
                    "ok": ok_scan,
                    "loaded": loaded_name,
                    "selected_save": cfg["selected_save"],
                    "saves": saves,
                    "data": live_payload,
                }, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                body = json.dumps({"ok": False, "error": str(e)}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            return

        if self.path.startswith("/api/rescan"):
            with CFG_LOCK:
                cfg = dict(CURRENT_CFG) if CURRENT_CFG else load_config()
            ok_scan, loaded_name, live_payload = run_scan_sync(cfg, force=True, wait_sec=0.0)
            body = json.dumps({"ok": ok_scan, "loaded": loaded_name, "data": live_payload}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path.startswith("/api/notes"):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(min(length, 200_000))
                parsed = json.loads(raw_body.decode("utf-8"))
                if isinstance(parsed, list):
                    tmp = NOTES_JSON.with_suffix(".tmp")
                    tmp.write_text(json.dumps(parsed[:100], ensure_ascii=False, indent=2), encoding="utf-8")
                    os.replace(tmp, NOTES_JSON)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            except Exception:
                self.send_response(400)
                self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def open_dashboard_browser(url: str):
    if os.name == "nt":
        candidates = [
            os.path.expandvars(r"%PROGRAMFILES%\BraveSoftware\Brave-Browser\Application\brave.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
            os.path.expandvars(r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe"),
        ]
        for exe in candidates:
            if exe and os.path.isfile(exe):
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}", "--window-size=1480,920"],
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    return
                except Exception:
                    pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def is_satisfactory_running() -> bool:
    if os.name != "nt":
        return True
    try:
        out = subprocess.check_output(
            ["tasklist", "/NH"],
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            text=True,
            errors="ignore",
        )
        return "factorygame" in out.lower()
    except Exception:
        return True


def watcher_loop(cfg, auto_game_mode=False, port=DEFAULT_PORT):
    with CFG_LOCK:
        CURRENT_CFG.clear()
        CURRENT_CFG.update(cfg)

    game_was_running = False

    try:
        run_scan_sync(cfg, force=False, wait_sec=0.0)
    except Exception as e:
        print(f"[FEHLER] Beim Start-Scan: {e}")

    while True:
        try:
            with CFG_LOCK:
                active_cfg = dict(CURRENT_CFG) if CURRENT_CFG else dict(cfg)
            poll_sec = max(3, int(active_cfg.get("poll_interval_seconds", 5)))
            is_dedicated = active_cfg.get("mode", "") in ("win_dedicated", "linux_dedicated")

            forced = RESCAN_EVENT.is_set()
            if forced:
                RESCAN_EVENT.clear()
                run_scan_sync(active_cfg, force=True, wait_sec=0.0)
            elif auto_game_mode and not is_dedicated:
                running = is_satisfactory_running()
                if running and not game_was_running:
                    game_was_running = True
                    open_dashboard_browser(f"http://localhost:{port}")
                    run_scan_sync(active_cfg, force=False, wait_sec=1.5)
                elif running:
                    run_scan_sync(active_cfg, force=False, wait_sec=1.5)
                elif not running and game_was_running:
                    time.sleep(3)
                    run_scan_sync(active_cfg, force=False, wait_sec=1.0)
                    game_was_running = False
                else:
                    RESCAN_EVENT.wait(timeout=10)
                    continue
            else:
                run_scan_sync(active_cfg, force=False, wait_sec=1.5)
        except Exception as e:
            print(f"[FEHLER] Beim Auslesen: {e}")
            poll_sec = 5

        RESCAN_EVENT.wait(timeout=poll_sec)


def main():
    global IS_SERVER_MODE
    auto_game_mode = "--autostart" in sys.argv
    server_mode_flag = "--server" in sys.argv
    open_browser_flag = "--open" in sys.argv
    IS_SERVER_MODE = server_mode_flag
    no_browser = (not open_browser_flag) and ("--no-browser" in sys.argv or auto_game_mode or server_mode_flag)

    print("=" * 64)
    print("  FacMonitoring v1.0 - Live-Telemetrie-Server")
    print("=" * 64)
    cfg = load_config()

    host = "0.0.0.0" if server_mode_flag else cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", DEFAULT_PORT))

    if server_mode_flag and cfg.get("mode") == "win_local" and os.name != "nt":
        cfg["mode"] = "linux_dedicated"

    t = threading.Thread(target=watcher_loop, args=(cfg, auto_game_mode, port), daemon=True)
    t.start()

    url = f"http://localhost:{port}"
    try:
        server = ThreadingHTTPServer((host, port), NoCacheHandler)
    except OSError:
        if not no_browser:
            open_dashboard_browser(url)
        return

    print(f"[SERVER] Lauscht auf: {host}:{port}")
    if server_mode_flag:
        try:
            import socket
            s_ip = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s_ip.connect(("8.8.8.8", 80))
            lan_ip = s_ip.getsockname()[0]
            s_ip.close()
            print(f"[SERVER] Netzwerk-Adresse (IP): http://{lan_ip}:{port}")
        except Exception:
            pass
    if not no_browser:
        open_dashboard_browser(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[STOP] FacMonitoring-Server beendet.")
        server.server_close()


if __name__ == "__main__":
    main()
