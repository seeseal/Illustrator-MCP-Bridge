"""Actions, menu commands, undo and other automation hooks."""
from illustrator_mcp.catalog import tool
from illustrator_mcp.catalog.specs._schema import PATH, boolean, integer, string

A = "automation"

#: Menu commands known to work without opening a dialog. Others may block until a person
#: closes the dialog, so run_menu_command refuses them unless allow_unlisted is true.
SAFE_MENU_COMMANDS = {
    "undo": "Edit > Undo", "redo": "Edit > Redo", "copy": "Edit > Copy", "paste": "Edit > Paste",
    "pasteFront": "Edit > Paste in Front", "pasteBack": "Edit > Paste in Back", "pasteInPlace": "Edit > Paste in Place",
    "clear": "Edit > Clear", "selectall": "Select > All", "deselectall": "Select > Deselect", "Inverse menu item": "Select > Inverse",
    "group": "Object > Group", "ungroup": "Object > Ungroup", "lock": "Object > Lock > Selection", "unlockAll": "Object > Unlock All",
    "hide": "Object > Hide > Selection", "showAll": "Object > Show All", "makeMask": "Object > Clipping Mask > Make",
    "releaseMask": "Object > Clipping Mask > Release", "compoundPath": "Object > Compound Path > Make",
    "noCompoundPath": "Object > Compound Path > Release", "sendToFront": "Object > Arrange > Bring to Front",
    "sendToBack": "Object > Arrange > Send to Back", "expandStyle": "Object > Expand Appearance", "Expand3": "Object > Expand",
    "OffsetPath v22": "Object > Path > Outline Stroke", "join": "Object > Path > Join", "average": "Object > Path > Average (dialog)",
    "outline": "Type > Create Outlines", "Live Pathfinder Add": "Pathfinder > Unite", "Live Pathfinder Subtract": "Pathfinder > Minus Front",
    "Live Pathfinder Intersect": "Pathfinder > Intersect", "Live Pathfinder Exclude": "Pathfinder > Exclude",
    "Live Pathfinder Divide": "Pathfinder > Divide", "Live Pathfinder Trim": "Pathfinder > Trim", "Live Pathfinder Merge": "Pathfinder > Merge",
    "Live Pathfinder Crop": "Pathfinder > Crop", "Live Pathfinder Outline": "Pathfinder > Outline",
    "Live Pathfinder Minus Back": "Pathfinder > Minus Back", "fitin": "View > Fit Artboard in Window", "fitall": "View > Fit All in Window",
    "actualsize": "View > Actual Size", "preview": "View > Outline / Preview", "ruler": "View > Rulers", "showguide": "View > Guides",
    "makeguide": "View > Guides > Make Guides", "releaseguide": "View > Guides > Release Guides", "clearguide": "View > Guides > Clear Guides",
    "snaptogrid": "View > Snap to Grid", "Find Fill Color menu item": "Select > Same > Fill Color",
    "Find Stroke Color menu item": "Select > Same > Stroke Color", "Find Appearance menu item": "Select > Same > Appearance",
    "doc-color-cmyk": "File > Document Color Mode > CMYK", "doc-color-rgb": "File > Document Color Mode > RGB",
    "Colors6": "Edit > Edit Colors > Convert to CMYK", "Colors5": "Edit > Edit Colors > Convert to RGB",
    "Colors3": "Edit > Edit Colors > Blend Front to Back", "Colors4": "Edit > Edit Colors > Blend Horizontally",
    "Colors7": "Edit > Edit Colors > Blend Vertically", "Colors8": "Edit > Edit Colors > Convert to Grayscale",
    "Colors9": "Edit > Edit Colors > Invert Colors", "Make Planet X": "Object > Live Paint > Make",
    "Expand Planet X": "Object > Live Paint > Expand", "Make Image Tracing": "Object > Image Trace > Make",
    "Expand Image Tracing": "Object > Image Trace > Expand", "Rasterize 8 menu item": "Object > Rasterize (dialog)",
    "Make Text Wrap": "Object > Text Wrap > Make", "Release Text Wrap": "Object > Text Wrap > Release",
    "Live Corner Widget": "View > Corner Widget", "Adobe Make Envelope with top object": "Object > Envelope Distort > Make with Top Object",
    "Release Envelope": "Object > Envelope Distort > Release", "Expand Envelope": "Object > Envelope Distort > Expand",
    "Adobe New Symbol Shortcut": "New symbol from selection (dialog)",
}

tool("run_action", A, "Play a recorded action from the Actions panel by set and action name.", """
app.doScript(args.action, args.set, false); return {played: args.set + " / " + args.action};
""", props={"action": string("Action name."), "set": string("Action set name.")}, required=["action", "set"],
     notes="Actions cannot be listed by script; ask the user for exact set and action names, or load an .aia with load_actions.")

tool("load_actions", A, "Load an action set from an .aia file (so run_action can play it), or unload one.", """
if (args.unload) { app.unloadAction(args.unload, ""); return {unloaded: args.unload}; }
app.loadAction(CAT.file(args.path, true)); return {loaded: args.path};
""", props={"path": PATH, "unload": string("Action set name to unload instead of loading.")})

tool("run_menu_command", A, "Run an Illustrator menu command by its command id (see list_menu_commands).", """
var safe = %s;
if (!safe[args.command] && !args.allow_unlisted) CAT.fail("UNLISTED_COMMAND", "\\"" + args.command + "\\" is not on the known-safe list; it may open a dialog that blocks Illustrator. Pass allow_unlisted=true to run it anyway.");
app.executeMenuCommand(args.command);
var d = app.documents.length ? app.activeDocument : null;
return {ran: args.command, menu: safe[args.command] || null, selection: d && d.selection ? d.selection.length : 0};
""" % ("{" + ", ".join('"%s": "%s"' % (k, v) for k, v in SAFE_MENU_COMMANDS.items()) + "}"),
     props={"command": string("Menu command id, e.g. 'Live Pathfinder Add'."),
            "allow_unlisted": boolean("Run commands not on the known list (may open a blocking dialog).", False)},
     required=["command"], test={"command": "fitin"})

tool("list_menu_commands", A, "Menu command ids run_menu_command knows to be safe, with the menu item each one is.", """
return {commands: %s};
""" % ("{" + ", ".join('"%s": "%s"' % (k, v) for k, v in SAFE_MENU_COMMANDS.items()) + "}"), read_only=True, test={})

tool("undo", A, "Undo the last steps (each catalog call is usually one or more undo steps).", """
for (var i = 0; i < args.steps; i++) app.undo(); return {undone: args.steps};
""", props={"steps": integer("How many steps.", minimum=1, maximum=100, default=1)}, test={"steps": 1})

tool("redo", A, "Redo steps that were undone.", """
for (var i = 0; i < args.steps; i++) app.redo(); return {redone: args.steps};
""", props={"steps": integer("How many steps.", minimum=1, maximum=100, default=1)}, test={"steps": 1})

tool("send_to_app", A, "Send ExtendScript to another Adobe app (Photoshop, InDesign...) with BridgeTalk and return its result.", """
var bt = new BridgeTalk(); bt.target = args.target; bt.body = args.script;
var result = null, error = null;
bt.onResult = function (r) { result = r.body; }; bt.onError = function (e) { error = e.body; };
bt.send(args.timeout);
return {target: args.target, result: result, error: error};
""", props={"target": string("BridgeTalk target, e.g. 'photoshop', 'indesign'."), "script": string("ExtendScript for the target app."),
            "timeout": integer("Seconds to wait.", minimum=1, maximum=300, default=30)},
     required=["target", "script"], notes="The target app must be installed; BridgeTalk launches it if needed.")
