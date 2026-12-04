/* Minimal safe Markdown subset. Raw HTML is text, links are HTTP(S) only. */
(() => {
  const esc = s => String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  function inline(s) {
    const rx=/(\x60[^\x60\n]+\x60|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\)|\[\^?\d+\]|\(\^\d+\)|\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g;
    let out="",end=0;
    for(const m of s.matchAll(rx)){
      out+=esc(s.slice(end,m.index));const x=m[0];end=m.index+x.length;
      if(x[0]==="\x60")out+="<code>"+esc(x.slice(1,-1))+"</code>";
      else if(x.startsWith("**"))out+="<strong>"+esc(x.slice(2,-2))+"</strong>";
      else if(x[0]==="*")out+="<em>"+esc(x.slice(1,-1))+"</em>";
      else if(/^\[\^?\d+\]$|^\(\^\d+\)$/.test(x)){const n=x.match(/\d+/)[0];out+='<a href="#cite-'+n+'" class="cite-ref" data-cite="'+n+'">['+n+']</a>';}
      else {const k=x.lastIndexOf("](");out+='<a target="_blank" rel="noopener noreferrer" href="'+esc(x.slice(k+2,-1))+'">'+esc(x.slice(1,k))+'</a>';}
    }
    return out+esc(s.slice(end));
  }
  const cells=s=>s.trim().replace(/^\||\|$/g,"").split(/(?<!\\)\|/).map(x=>x.trim().replace(/\\\|/g,"|"));
  const separator=s=>s.includes("|")&&cells(s).every(x=>/^:?-{3,}:?$/.test(x));
  function render(src) {
    const lines=String(src||"").replace(/\r\n?/g,"\n").split("\n"), out=[];
    let i=0;
    while(i<lines.length){
      const line=lines[i];
      if(!line.trim()){i++;continue;}
      const fence=line.match(/^\s*(\x60{3,}|~{3,})(.*)$/);
      if(fence){i++;const code=[];while(i<lines.length&&!lines[i].trim().startsWith(fence[1]))code.push(lines[i++]);if(i<lines.length)i++;out.push('<pre data-lang="'+esc(fence[2].trim())+'"><code>'+esc(code.join("\n"))+'</code></pre>');continue;}
      const head=line.match(/^(#{1,6})\s+(.+)$/);
      if(head){const n=head[1].length;out.push("<h"+n+">"+inline(head[2])+"</h"+n+">");i++;continue;}
      if(i+1<lines.length&&line.includes("|")&&separator(lines[i+1])){
        const header=cells(line), rows=[];i+=2;
        while(i<lines.length&&lines[i].includes("|")&&lines[i].trim()){rows.push(cells(lines[i++]));}
        out.push('<div class="table-wrap"><table><thead><tr>'+header.map(x=>"<th>"+inline(x)+"</th>").join("")+'</tr></thead><tbody>'+rows.map(r=>"<tr>"+header.map((_,n)=>"<td>"+inline(r[n]||"")+"</td>").join("")+"</tr>").join("")+'</tbody></table></div>');continue;
      }
      const list=line.match(/^\s*([-*+]|\d+\.)\s+(.+)$/);
      if(list){const tag=/^\d/.test(list[1])?"ol":"ul", items=[];while(i<lines.length){const m=lines[i].match(/^\s*([-*+]|\d+\.)\s+(.+)$/);if(!m||(/^\d/.test(m[1])?"ol":"ul")!==tag)break;items.push("<li>"+inline(m[2])+"</li>");i++;}out.push("<"+tag+">"+items.join("")+"</"+tag+">");continue;}
      if(/^>\s?/.test(line)){const q=[];while(i<lines.length&&/^>\s?/.test(lines[i]))q.push(inline(lines[i++].replace(/^>\s?/,"")));out.push("<blockquote>"+q.join("<br>")+"</blockquote>");continue;}
      if(/^\s*(---+|\*\*\*+)\s*$/.test(line)){out.push("<hr>");i++;continue;}
      out.push("<p>"+inline(line)+"</p>");i++;
    }
    return out.join("");
  }
  window.DMMarkdown={render};
})();
