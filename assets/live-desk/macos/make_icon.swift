import AppKit

let output = CommandLine.arguments[1]
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1024, pixelsHigh: 1024,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1) -> NSColor {
    NSColor(calibratedRed: r/255, green: g/255, blue: b/255, alpha: a)
}
let background = NSBezierPath(roundedRect: NSRect(x: 50,y: 50,width: 924,height: 924), xRadius: 210,yRadius: 210)
let shadow = NSShadow(); shadow.shadowColor = color(5,18,35,0.4); shadow.shadowBlurRadius = 30; shadow.shadowOffset = NSSize(width: 0,height: -12)
shadow.set()
NSGradient(starting: color(56,78,104),ending: color(15,28,47))!.draw(in: background, angle: -70)
NSShadow().set()
color(141,164,192,0.35).setStroke(); background.lineWidth=3; background.stroke()
let panel = NSBezierPath(roundedRect: NSRect(x: 154,y: 230,width: 650,height: 550),xRadius: 95,yRadius: 95)
let base = NSBezierPath(roundedRect: NSRect(x: 154,y: 213,width: 650,height: 550),xRadius: 95,yRadius: 95)
color(123,90,34).setFill();base.fill()
let panelShadow = NSShadow();panelShadow.shadowColor=color(0,8,22,0.5);panelShadow.shadowBlurRadius=35;panelShadow.shadowOffset=NSSize(width: 7,height: -24);panelShadow.set()
NSGradient(starting:color(255,231,159),ending:color(209,164,59))!.draw(in:panel,angle:-80)
NSShadow().set()
color(255,245,206,0.9).setStroke();panel.lineWidth=3;panel.stroke()
let fin = NSBezierPath();fin.move(to:NSPoint(x:802,y:612));fin.line(to:NSPoint(x:884,y:663));fin.curve(to:NSPoint(x:905,y:649),controlPoint1:NSPoint(x:899,y:673),controlPoint2:NSPoint(x:905,y:665));fin.line(to:NSPoint(x:905,y:361));fin.curve(to:NSPoint(x:884,y:347),controlPoint1:NSPoint(x:905,y:345),controlPoint2:NSPoint(x:899,y:337));fin.line(to:NSPoint(x:802,y:398));fin.close()
NSGradient(starting:color(239,208,118),ending:color(190,141,46))!.draw(in:fin,angle:-90)
let outer = NSBezierPath(ovalIn:NSRect(x:284,y:316,width:390,height:390))
NSGradient(starting:color(32,48,70),ending:color(16,29,48))!.draw(in:outer,angle:-90)
color(139,103,35,0.55).setStroke();outer.lineWidth=6;outer.stroke()
let ring = NSBezierPath(ovalIn:NSRect(x:321,y:353,width:316,height:316));color(232,195,101).setStroke();ring.lineWidth=8;ring.stroke()
let inner = NSBezierPath(ovalIn:NSRect(x:357,y:389,width:244,height:244))
NSGradient(starting:color(75,101,132),ending:color(25,43,66))!.draw(in:inner,angle:-70)
let shine = NSBezierPath(ovalIn:NSRect(x:383,y:526,width:85,height:57));color(173,198,223,0.22).setFill();shine.fill()
let led = NSBezierPath(ovalIn:NSRect(x:698,y:682,width:34,height:34));color(158,72,66).setFill();led.fill()
let ledShine = NSBezierPath(ovalIn:NSRect(x:704,y:701,width:13,height:9));color(255,200,173,0.6).setFill();ledShine.fill()
NSGraphicsContext.restoreGraphicsState()
try rep.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:output))
