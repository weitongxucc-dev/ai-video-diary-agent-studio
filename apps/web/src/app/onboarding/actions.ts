"use server";

import { redirect } from "next/navigation";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { completeOnboarding } from "@/lib/api.server";

export async function completeOnboardingAction(): Promise<never> {
  // Local completion needs the browser member token and consent on /welcome.
  if (isLocalAuthMode()) redirect("/");
  let completed = false;
  try {
    const result = await completeOnboarding();
    completed = result.completed;
  } catch {
    redirect("/onboarding?error=completion");
  }

  if (!completed) {
    redirect("/onboarding?error=completion");
  }
  redirect("/");
}
