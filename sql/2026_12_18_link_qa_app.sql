-- Link scorecard agents to the QA app. Run once in the scorecard Supabase project.
alter table public.agents add column if not exists qa_agent_id text;
alter table public.agents add column if not exists qa_aliases text;

update public.agents a set qa_agent_id = v.qa_id
from (values
  ('Aga Luague','9200597'), ('Anthonette Khaye Denosta','10544692'), ('Cham','10376710'),
  ('Channie T','10876872'), ('Chelle','10877331'), ('Elizabeth Alerta','9571256'),
  ('Ella Mae Calinawan','10877262'), ('Erwin','9817286'), ('Faith Aragon','11246320'),
  ('Henna Portugal','10544722'), ('Jewel Christine Cuizon','11246312'), ('John Batomalaque','10329254'),
  ('Jojo Mompar','10330270'), ('Jose Mikhail Yap','10877298'), ('July Delima','10877348'),
  ('Mark','9817435'), ('Marylyn Yari Aquino','10877398'), ('Mitch','11246311'),
  ('Niño Villafuerte','10373232'), ('Noreen Albacite','10230256'), ('Petter','10877011'),
  ('Rencewil Alemania','10230262'), ('Stella Marie Albacite','9446880')
) as v(name, qa_id)
where a.name = v.name;

select name, qa_agent_id from public.agents order by qa_agent_id nulls first, name;
