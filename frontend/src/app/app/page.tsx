import { redirect } from "next/navigation";

// The old single-page app was replaced by the studio; keep old links working.
export default function LegacyApp() {
  redirect("/studio");
}
