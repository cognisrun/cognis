<script lang="ts">
  import { flushSync } from 'svelte';
  import MathText from './MathText.svelte';
  import { blockChildren, type RichBlock } from '$lib/rich-deliverable';
  import { instruction, solution, type Quiz } from './quiz';

  let { blocks, cs }: { blocks: RichBlock[]; cs: boolean } = $props();
  let printing = $state(false);
  function collect(items: RichBlock[]): Quiz[] {
    return items.flatMap(b => b.type === 'quiz' ? [b as unknown as Quiz] : collect(blockChildren(b)));
  }
</script>

<svelte:window onbeforeprint={() => flushSync(() => { printing = true; })}
  onafterprint={() => flushSync(() => { printing = false; })} />

{#if printing}
  {@const quizzes = collect(blocks)}
  {#if quizzes.length}
    <div class="quiz-sheet">
      {#each quizzes as quiz}
        <h3>{quiz.title}</h3>
        <ol>
          {#each quiz.questions as q}
            <li><MathText text={q.prompt} enabled={quiz.math} {cs} /> ({instruction(q, cs)})
              {#each q.options ?? [] as o, i}<div>{String.fromCharCode(65+i)}) <MathText text={o.label} enabled={quiz.math} {cs} /></div>{/each}
              <div>________________</div>
            </li>
          {/each}
        </ol>
      {/each}
      <h2>{cs ? 'Řešení' : 'Answer key'}</h2>
      {#each quizzes as quiz}
        <h3>{quiz.title}</h3>
        <ol>
          {#each quiz.questions as q}
            {@const result = solution(q, cs)}
            <li><MathText text={result.answer} enabled={quiz.math} {cs} /> — <MathText text={result.key.explanation} enabled={quiz.math} {cs} /></li>
          {/each}
        </ol>
      {/each}
    </div>
  {/if}
{/if}

<style>
  @media screen { .quiz-sheet { display:none; } }
  h2 { break-before: page; }
  ol { list-style: decimal; padding-inline-start: 2rem; }
  li { break-inside: avoid; overflow-wrap: anywhere; }
</style>
