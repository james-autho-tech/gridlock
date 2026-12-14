# Overview picture

The Overview's power-flow picture is a 3D render made by `render_house.py`: a forecourt at night. The canopy's roof is
the solar panels, the shop is the home, the car charges at the pump, the battery is the cabinet on the left, the heat
pump stands against the shop and the grid comes in from the pole. The live wires, pulses and figures are drawn over
it in the dashboard, and so are the price sign (price now, cheapest coming rate, export price) and the pump's screen
(the car's charging rate and cost per hour, or the next cheap time).

    blender -b -P tools/house/render_house.py -- /tmp/house 192
    magick /tmp/house/house.png -quality 86 -define webp:alpha-quality=90 gridlock_addon/rootfs/opt/gridlock-web/assets/house.webp
    cp /tmp/house/house.json gridlock_addon/rootfs/opt/gridlock-web/assets/house.json

Needs Blender 4.2 LTS (rendered on CPU with Cycles, about 20 s on 32 cores). `house.json` holds every wire route,
label anchor and live face (the sign and the pump screen: top-left, top-right and bottom-left corners) projected onto
the picture in pixels, so after changing the scene always copy both files together.
