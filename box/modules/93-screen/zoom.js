import GestureHandler from "./core/input/gesturehandler.js";

// noVNC's gestures turn a pinch into scroll-wheel clicks on the display; without them the phone's browser zooms, and a tap still arrives as a click
GestureHandler.prototype.attach = () => {};
document.body.style.touchAction = "manipulation";
