import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import "./index.css";
import App from "./App.tsx";
import { trackKeysShown } from "./lib/keyboardShortcuts";
import { noteVisit } from "./lib/newsSeen";

noteVisit();
trackKeysShown();

createRoot(document.getElementById("root")!).render(
	<BrowserRouter>
		<App />
	</BrowserRouter>,
);

